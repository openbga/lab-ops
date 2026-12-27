"""Staff pages for client organizations: the list, the record page, and create/edit forms for
organizations and their contacts. Every staff role reads; MANAGE_ROLES change (clients.services
checks again)."""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Exists, Min, OuterRef, Q
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.text import Truncator
from django.views.decorators.cache import never_cache

from accounts.grant_ends import has_ended, last_day_of
from accounts.models import User
from accounts.roles import effective_roles
from agreements import selectors as contracts
from checklists.onboarding import selectors as onboarding
from core import access, modules
from core.addresses import US_FORMAT
from core.concurrency import one_reading, reading_account
from core.grids import active_filters
from core.lists import list_response, return_list_params, toolbar_context
from core.models import AccessKind, AuditEvent
from pickups.services import sites_for
from region_access.clients import require_client, staff_clients, without_region
from region_access.scope import policy_off, region_grants

from .account_filters import ending_before, filter_owner
from .forms import (
    ClientEditForm,
    ClientFilter,
    ClientForm,
    ContactEditForm,
    ContactForm,
    PortalAccessForm,
    SiteEditForm,
    SiteForm,
    TimelineFilter,
)
from .models import Client, ClientContact, ClientSite, PortalAccess
from .permissions import require_client_manager
from .services import (
    CHANGED,
    UNSHOWN,
    add_contact,
    create_client,
    create_site,
    set_portal_access,
    update_client,
    update_contact,
    update_site,
)
from .timeline import STATUS_LABELS, timeline_page

CLIENT_COLUMNS = {
    name: name
    for name in (
        "name",
        "account_number",
        "organization_type",
        "email",
        "phone",
        "city",
        "state",
        "is_active",
    )
}
INACTIVE_NOTICE = "This organization is inactive. Its records and history stay readable."
RECENT = 8


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _history(model_label, pk, limit=None):
    events = (
        AuditEvent.objects.filter(object_type=model_label, object_id=str(pk))
        .select_related("actor")
        .order_by("-occurred_at")
    )
    return events[:limit] if limit else events


def _refine(queryset, cleaned, user):
    queryset = filter_owner(queryset, cleaned, user)
    if day := cleaned.get("portal_before"):
        expiring = ending_before(day).filter(client_id=OuterRef("pk"))
        queryset = queryset.filter(Exists(expiring))
    if cleaned.get("region") == "none":
        queryset = without_region(queryset, user)
    if cleaned.get("state"):
        queryset = queryset.filter(country__in=US_FORMAT)
    if cleaned.get("contacts") == "none":
        queryset = queryset.exclude(contacts__is_active=True)
    return queryset


def list_query(user, *, roles=None):
    """The directory checks roles here unless the dashboard supplies them from its reading."""
    return {
        "queryset": staff_clients(user, roles=roles).select_related("parent"),
        "form_class": ClientFilter,
        "search_fields": ("name", "account_number", "email", "phone", "city"),
        "filter_fields": {
            "country": "country",
            "state": "state",
            "organization_type": "organization_type",
        },
        "refine": lambda queryset, cleaned: _refine(queryset, cleaned, user),
    }


def _directory_page(view):
    """Read the account, organization and related records together. POST services
    take their own locks and may discover that the target has gone out of scope."""

    @transaction.non_atomic_requests
    @login_required
    @wraps(view)
    def page(request, *args, **kwargs):
        if request.method == "POST":
            try:
                response = view(request, *args, **kwargs)
                if response.status_code == 200 and "pk" in kwargs:
                    # A form with errors must not redisplay a client lost during validation.
                    require_client(request.user, kwargs["pk"])
                return response
            except (
                Client.DoesNotExist,
                ClientSite.DoesNotExist,
                ClientContact.DoesNotExist,
            ) as exc:
                raise Http404 from exc
        with one_reading():
            reading_account(request)
            return view(request, *args, **kwargs)

    return page


@_directory_page
def client_list(request):
    directory = list_query(request.user)
    directory["queryset"] = directory["queryset"].annotate(
        has_active_contact=Exists(
            ClientContact.objects.filter(client=OuterRef("pk"), is_active=True)
        )
    )
    more = (
        "organization_type",
        "country",
        "state",
        "contacts",
        "account_owner",
        "owner_person",
        "portal_before",
    )
    if region_grants(request.user).filter(~policy_off(), region=None).exists():
        more += ("region",)
    return list_response(
        request,
        **directory,
        columns=CLIENT_COLUMNS,
        default_sort="name",
        template="clients/client_list.html",
        title="Client organizations",
        placeholder="Organization, account code, email, phone or city",
        inline=("active",),
        more=more,
    )


@_directory_page
def client_create(request):
    require_client_manager(request.user)
    # Bound for every POST, an empty one included, so it says what is missing.
    form = ClientForm(request.POST if request.method == "POST" else None, user=request.user)
    list_url = reverse("clients:client-list")
    if request.method == "POST" and form.is_valid():
        try:
            client = create_client(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, f"{client.name} added.")
            return redirect("clients:client-detail", pk=client.pk)
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": "New client organization",
            "submit_label": "Create organization",
            "form": form,
            "crumbs": [("Client organizations", list_url), ("New organization", None)],
            "cancel_url": list_url,
        },
    )


@_directory_page
def client_edit(request, pk):
    require_client_manager(request.user)
    client = get_object_or_404(staff_clients(request.user), pk=pk)
    name = client.name  # a failed ModelForm validation copies the input onto the instance
    record_url = reverse("clients:client-detail", kwargs={"pk": client.pk})
    form = ClientEditForm(
        request.POST if request.method == "POST" else None,
        instance=client,
        user=request.user,
        initial={"expected_revision": client.revision},
    )
    if request.method == "POST" and form.is_valid():
        try:
            update_client(actor=request.user, client_id=client.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return _after_address_change(request, client)
    elif form.is_bound and _posted_revision(form) not in (
        None,
        staff_clients(request.user).filter(pk=client.pk).values_list("revision", flat=True).first(),
    ):
        # Refused by the form itself (a choice no longer offered, such as an owner replaced and
        # deactivated meanwhile), on a page drawn before another change (read now, after the
        # form's checks): say so first.
        form.add_error(None, CHANGED)
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": f"Edit {name}",
            "submit_label": "Save changes",
            "form": form,
            "object": client,
            "inactive_notice": INACTIVE_NOTICE,
            "crumbs": [
                ("Client organizations", reverse("clients:client-list")),
                (name, record_url),
                ("Edit", None),
            ],
            "cancel_url": record_url,
        },
    )


def _after_address_change(request, client):
    if staff_clients(request.user).filter(pk=client.pk).exists():
        return redirect("clients:client-detail", pk=client.pk)
    messages.info(request, "The organization is now outside your regions.")
    return redirect("clients:client-list")


def _posted_revision(form):
    """The revision a posted form was drawn with, read as the form's own field reads it; None
    when it is missing or unreadable (then nothing says another person changed the record)."""
    field = form.fields["expected_revision"]
    try:
        return field.clean(
            field.widget.value_from_datadict(form.data, form.files, "expected_revision")
        )
    except ValidationError:
        return None


def _portal_accounts(client):
    """Portal accounts of the organization, each with `current_access`: its PortalAccess when
    granted for this organization, else None (not set, or left from another organization). An
    access carries `last_day` (its end as a day, or None) and `ended` (its end has passed by the
    database's clock, read in the same statement: accounts.grant_ends)."""
    accounts = list(
        User.objects.filter(client=client)
        .select_related("portal_access__contact")
        .prefetch_related("portal_access__sites", "portal_access__approval_sites")
        .annotate(access_ended=has_ended("portal_access__ends_at"))
        .order_by("-is_active", "email")
    )
    for account in accounts:
        access = getattr(account, "portal_access", None)
        account.current_access = access if access and access.applies_to(account) else None
        if account.current_access is not None:
            access.last_day = last_day_of(access.ends_at)
            access.ended = account.access_ended
    return accounts


def _onboarding(user, client):
    if not modules.is_enabled("checklists"):
        return None
    runs = onboarding.runs(user).filter(client=client)
    can_start = client.is_active and onboarding.can_manage(user, client)
    count = runs.count()
    if not count and not can_start:
        return None
    pending = Q(steps__outcome="")
    return {
        "can_start": can_start,
        "count": count,
        "recent": runs.annotate(
            total=Count("steps"),
            recorded=Count("steps", filter=~pending),
            next_due=Min("steps__due_on", filter=pending),
        ).order_by("-created_at", "-pk")[:5],
    }


def _agreements(user, client):
    if not modules.is_enabled("agreements"):
        return None
    records = contracts.agreements(user).filter(client=client)
    can_start = client.is_active and contracts.can_manage_client(user, client)
    count = records.count()
    if not count and not can_start:
        return None
    return {
        "can_start": can_start,
        "count": count,
        "recent": records.select_related("reviewer").order_by("-created_at", "-pk")[:5],
    }


def _toc(*, onboarding, agreements, **counts):
    """On-this-page anchors of the organization page, in page order, with counts."""
    sections = [
        ("organization-heading", "Organization"),
        ("requests-heading", f"Open tickets ({counts['requests']})"),
        ("problem-reasons", "Problem reasons"),
    ]
    if onboarding:
        sections.append(("onboarding-heading", f"Onboarding ({onboarding['count']})"))
    if agreements:
        sections.append(("agreements-heading", f"Agreements ({agreements['count']})"))
    return sections + [
        ("sites-heading", f"Sites ({counts['sites']})"),
        ("contacts-heading", f"Contacts ({counts['contacts']})"),
        ("portal-heading", f"Portal accounts ({counts['portal']})"),
        ("history-heading", "History"),
    ]


def staff_request_url(request_id):
    """URL of the staff ticket page."""
    return reverse("desk:request-detail", args=[request_id])


def new_request_url(client):
    """The staff intake form with the organization preselected."""
    return f"{reverse('desk:request-create')}?client={client.pk}"


def _requests_overview(request, client, roles):
    """Open requests and counts by status for one organization, read through staff_requests so
    restricted categories stay hidden from staff who may not read them (C5)."""
    from desk.models import Status
    from desk.report_views import client_problem_panel
    from desk.selectors import staff_requests

    requests = staff_requests(request.user, roles=roles).filter(client=client)
    counts = dict(requests.values("status").annotate(n=Count("pk")).values_list("status", "n"))
    open_statuses = (Status.OPEN, Status.WAITING_CLIENT, Status.WAITING_THIRD_PARTY)
    open_requests = list(
        requests.filter(status__in=open_statuses)
        .select_related("site", "team", "assignee", "category")
        .order_by("-updated_at", "-pk")[:RECENT]
    )
    for item in open_requests:
        item.staff_url = staff_request_url(item.pk)
    return {
        "status_counts": [(code, label, counts.get(code, 0)) for code, label in Status.choices],
        "open_count": sum(counts.get(code, 0) for code in open_statuses),
        "total_requests": sum(counts.values()),
        "open_requests": open_requests,
        "problem_report": client_problem_panel(request, client, requests),
    }


@never_cache
@_directory_page
def client_detail(request, pk):
    roles = effective_roles(request.user)
    scope = staff_clients(request.user, roles=roles)
    client = get_object_or_404(
        scope.select_related("parent", "account_owner").annotate(
            parent_visible=Exists(scope.filter(pk=OuterRef("parent_id")))
        ),
        pk=pk,
    )
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    contacts = list(client.contacts.prefetch_related("sites"))
    portal_users = list(_portal_accounts(client))
    sites = list(
        client.sites.annotate(
            pickups_visible=Exists(sites_for(request.user, roles=roles).filter(pk=OuterRef("pk")))
        ).order_by("-is_active", "name", "pk")
    )
    overview = _requests_overview(request, client, roles)
    onboarding_panel = _onboarding(request.user, client)
    agreement_panel = _agreements(request.user, client)
    return render(
        request,
        "clients/client_detail.html",
        {
            "page_title": client.name,
            "list_url": reverse(
                "clients:client-list", query=return_list_params(request, ClientFilter)
            ),
            "open_tickets_url": reverse(
                "desk:request-list", query={"view": "all", "status": "active", "client": client.pk}
            ),
            "client": client,
            "children": scope.filter(parent=client).order_by("-is_active", "name"),
            "contacts": contacts,
            "has_active_contact": any(contact.is_active for contact in contacts),
            "sites": sites,
            "portal_users": portal_users,
            **overview,
            "new_request_url": new_request_url(client) if client.is_active else "",
            "can_invite": request.user.is_active and request.user.is_superuser,
            "inactive_notice": INACTIVE_NOTICE,
            "history": _history("clients.client", client.pk, RECENT),
            "onboarding": onboarding_panel,
            "agreements": agreement_panel,
            "toc": _toc(
                onboarding=onboarding_panel,
                agreements=agreement_panel,
                requests=overview["open_count"],
                sites=len(sites),
                contacts=len(contacts),
                portal=len(portal_users),
            ),
        },
    )


@_directory_page
def portal_access_edit(request, pk, user_pk):
    require_client_manager(request.user)
    client = get_object_or_404(staff_clients(request.user), pk=pk)
    account = get_object_or_404(User, pk=user_pk, client=client)
    stored = (
        PortalAccess.objects.filter(user=account)
        .select_related("contact")
        .annotate(ended=has_ended())
        .first()
    )
    # Access granted for another organization (the account was moved) shows as not set; saving
    # replaces it, with a reason because a record exists.
    access = stored if stored and stored.applies_to(account) else None
    granted = bool(access and (access.whole_organization or access.sites.exists()))
    initial = {
        "contact": access.contact_id if access else None,
        "scope": "sites"
        if access and not access.whole_organization and granted
        else "organization",
        "last_day": last_day_of(access.ends_at) if access else None,
        "shown_last_day": last_day_of(access.ends_at) if access else None,
        "expected_revision": stored.revision if stored else 0,
    }
    data = request.POST if request.method == "POST" else None
    # A page that sent back no shown day is read as showing the stored end's day as the service
    # holds it (UNSHOWN), not as read here.
    unshown = data is not None and "shown_last_day" not in data
    if unshown:
        # Drawn again (after a refusal) with the stored end's day as read here.
        data = data.copy()
        shown = initial["shown_last_day"]
        data["shown_last_day"] = shown.isoformat() if shown else ""
    form = PortalAccessForm(data, account=account, access=stored, initial=initial)
    record_url = reverse("clients:client-detail", kwargs={"pk": client.pk})
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            set_portal_access(
                actor=request.user,
                user_id=account.pk,
                contact=data["contact"],
                whole_organization=data["whole_organization"],
                sites=data.get("sites") or (),
                approve_organization=data["approve_organization"],
                approval_sites=data.get("approval_sites") or (),
                last_day=data.get("last_day"),
                # As the page showed it.
                shown_last_day=UNSHOWN if unshown else data.get("shown_last_day"),
                expected_client_id=client.pk,  # the organization this form was decided for
                expected_revision=data.get("expected_revision"),
                reason=data.get("reason", ""),
            )
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Portal access saved.")
            return redirect(record_url)
    name = account.get_full_name() or account.get_username()
    return render(
        request,
        "clients/portal_access_form.html",
        {
            "page_title": f"Portal access of {name}",
            "client": client,
            "account": account,
            "access": access,
            "granted": granted,
            "form": form,
            "cancel_url": record_url,
            "history": _history("clients.portalaccess", stored.pk) if stored else [],
        },
    )


@_directory_page
def contact_edit(request, pk, contact_pk=None):
    require_client_manager(request.user)
    client = get_object_or_404(staff_clients(request.user), pk=pk)
    contact = get_object_or_404(ClientContact, pk=contact_pk, client=client) if contact_pk else None
    if contact:
        form = ContactEditForm(
            request.POST or None,
            instance=contact,
            client=client,
            initial={"expected_revision": contact.revision},
        )
    else:
        form = ContactForm(request.POST or None, client=client)
    if request.method == "POST" and form.is_valid():
        try:
            if contact:
                update_contact(actor=request.user, contact_id=contact.pk, **form.cleaned_data)
            else:
                add_contact(actor=request.user, client_id=client.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Contact saved.")
            return redirect("clients:client-detail", pk=client.pk)
    return render(
        request,
        "clients/contact_form.html",
        {
            "page_title": f"Edit {contact.name}" if contact else "Add contact",
            "client": client,
            "form": form,
            "contact": contact,
            "history": _history("clients.clientcontact", contact.pk) if contact else [],
        },
    )


@_directory_page
def site_edit(request, pk, site_pk=None):
    require_client_manager(request.user)
    client = get_object_or_404(staff_clients(request.user), pk=pk)
    site = get_object_or_404(ClientSite, pk=site_pk, client=client) if site_pk else None
    record_url = reverse("clients:client-detail", kwargs={"pk": client.pk})
    if site:
        name = site.name
        form = SiteEditForm(
            request.POST or None, instance=site, initial={"expected_revision": site.revision}
        )
    else:
        form = SiteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            if site:
                update_site(actor=request.user, site_id=site.pk, **form.cleaned_data)
            else:
                create_site(actor=request.user, client_id=client.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Site saved.")
            return _after_address_change(request, client)
    return render(
        request,
        "clients/site_form.html",
        {
            "page_title": f"Edit {name}" if site else "Add site",
            "submit_label": "Save changes" if site else "Add site",
            "form": form,
            "object": site,
            "inactive_notice": "This site is inactive. Its tickets and history are kept.",
            "crumbs": [
                ("Client organizations", reverse("clients:client-list")),
                (client.name, record_url),
                (f"Edit {name}" if site else "Add site", None),
            ],
            "cancel_url": record_url,
            "history": _history("clients.clientsite", site.pk) if site else [],
        },
    )


ENTRY_HEADINGS = {
    "opened": "Ticket opened",
    "status": "Status changed",
    "reply": "Reply, visible to the client",
    "note": "Internal note",
    "contact": "Logged contact",
}


def _describe_entry(item):
    """Title, text and detail line of one request entry on the timeline (history_item)."""
    entry = item["entry"]
    request = entry.request
    title = ENTRY_HEADINGS[item["kind"]]
    if item["kind"] == "status":
        title += f": {STATUS_LABELS.get((entry.event_data or {}).get('new'), '')}"
    item["title"] = f"{title} · {request.number}"
    detail = [request.subject]
    if request.site_id:
        detail.append(request.site.name)
    if entry.kind == "contact":
        detail += [
            entry.get_contact_direction_display(),
            entry.get_contact_channel_display(),
            entry.get_contact_outcome_display(),
        ]
        if entry.contact_with:
            detail.append(entry.contact_with)
    if entry.withdrawn_at:
        detail.append("Withdrawn from client view")
    item["detail"] = " · ".join(part for part in detail if part)
    item["text"] = Truncator(entry.body).chars(280) if entry.body else ""
    item["request_url"] = staff_request_url(entry.request_id)


@_directory_page
def client_timeline(request, pk):
    client = get_object_or_404(staff_clients(request.user), pk=pk)
    form = TimelineFilter(request.GET, client=client)
    valid = form.is_valid()
    kind = form.cleaned_data["kind"] if valid else ""
    site = form.cleaned_data["site"] if valid else None
    page_obj = timeline_page(
        request.user,
        client,
        kinds=[kind] if kind else None,
        site=site,
        page=request.GET.get("page"),
    )
    if not valid:
        page_obj.object_list = []
    for item in page_obj.object_list:
        if "entry" in item:
            _describe_entry(item)
    chips = active_filters(request, form) if valid else []
    record_url = reverse("clients:client-detail", kwargs={"pk": client.pk})
    response = render(
        request,
        "clients/client_timeline.html",
        {
            "page_title": f"Timeline of {client.name}",
            "client": client,
            "filter_form": form,
            "active_filters": chips,
            **toolbar_context(form, chips, inline=("kind", "site")),
            "page_obj": page_obj,
            "record_url": record_url,
        },
    )
    # The timeline shows the start of each entry's text: each ticket whose entries this page
    # shows is recorded, once (core.access).
    for item in page_obj.object_list:
        if "entry" in item:
            access.note(request, AccessKind.TIMELINE, ticket_id=item["entry"].request_id)
    return response
