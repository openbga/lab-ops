"""Staff request pages: the list with its views and bulk actions, Find, the new-request form, the
request page with its composer and action forms, and the request's audit history.

Every read starts from desk.selectors.staff_requests (or desk.lists, which does), so a request
the user may not read answers 404 on every route. The ticket's page alone starts from
openable_requests, which adds a restricted ticket the user opened with emergency access
(desk.emergency): drawn then with nothing to change, and every action route still answers 404.
Every change goes through desk.services.
"""

from urllib.parse import parse_qsl, urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, connection, transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.http import Http404, HttpResponseBadRequest, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers, patch_cache_control
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts import kept
from accounts.acting import hold_actor
from accounts.roles import effective_roles, require_staff
from attachments.selectors import with_files
from attachments.services import add_entry_with_files, create_request_with_files
from core import access, modules
from core.concurrency import one_reading, reading_account
from core.grids import GridRequest, chosen_query
from core.ids import ascii_digits, whole_number
from core.lists import list_response
from core.models import AccessCapacity, AccessKind, AccessRecord
from core.preferences import apply_saved_grid, drop_unchosen
from jobs.actor import is_system_account
from links.search import request_ids_for_identifier
from locations.models import locations_enabled
from locations.timezones import additional_laboratories
from pickups.outcomes import has_pickup, staff_pickup
from region_access.clients import staff_clients
from service_levels.templatetags.clocks import clock_parts
from taxonomy import terms
from taxonomy.models import RequestCategory
from taxonomy.services import allows_privacy_intake
from work_time.services import work_zone
from work_time.summary import time_summary

from . import emergency, opened, saved_views, services
from .duplicate_links import duplicate_links, visible_entries
from .exports import queue_token
from .forms import (
    AssignForm,
    BulkForm,
    ComplaintDecisionForm,
    ComplaintRecordForm,
    ComplaintReviewForm,
    CountryCorrectionForm,
    EntryForm,
    PropertiesForm,
    ReasonForm,
    RequestCreateForm,
    SavedViewForm,
    StatusForm,
    WithdrawForm,
    person_name,
    ticket_revision,
)
from .lists import (
    COLUMNS,
    DAY_FILTERS,
    DEFAULT_SORT,
    DEFAULT_VIEW,
    INLINE,
    LOCATION_FILTERS,
    MORE,
    SAVED_FILTERS,
    SEARCH_FIELDS,
    SYSTEM_VIEWS,
    RequestFilter,
    base_queryset,
    grouped_columns,
    list_query,
    ordered_requests,
)
from .models import (
    ComplaintReview,
    EntryKind,
    RequestEntry,
    SavedView,
    ServiceRequest,
    ShiftHandover,
    Status,
)
from .permissions import is_supervisor
from .portal_scope import portal_audience
from .problem_reasons.models import CATEGORY_KEYS as PROBLEM_REASON_CATEGORIES
from .problem_reasons.services import applied_version
from .queues import queue_counts
from .record.conversation import ticket_history
from .selectors import (
    emergency_requests,
    openable_requests,
    patient_grant,
    staff_requests,
)
from .timeline import describe, placement_correction
from .visibility import with_assistant_names

NEIGHBOUR_WINDOW = 2000  # requests of the list scanned for previous and next


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _request_or_404(user, pk):
    try:
        return (
            staff_requests(user)
            .select_related(
                "client",
                "site",
                "contact",
                "category__parent",
                "team",
                "assignee",
                "created_by",
                "problem_reason",
            )
            .get(pk=pk)
        )
    except ServiceRequest.DoesNotExist:
        raise Http404("No such ticket.") from None


def _openable_or_404(user, pk):
    """The ticket `user` may open on its own page (desk.selectors.openable_requests: one it may
    read, or a restricted ticket it opened with emergency access), or 404."""
    from approvals.runtime_models import Current
    from ticket_tasks.models import Task

    roles = effective_roles(user)
    ordinary = staff_requests(user, roles=roles).filter(pk=OuterRef("pk"))
    try:
        return (
            openable_requests(user, roles=roles)
            .annotate(
                work_only=Q(category__is_restricted=False) & ~Exists(ordinary),
                has_pickup=has_pickup(),
                has_tasks=Exists(Task.objects.filter(ticket_id=OuterRef("pk"))),
                has_approvals=Exists(Current.objects.filter(ticket_id=OuterRef("pk"))),
            )
            .select_related(
                "filled_form",
                "region",
                "laboratory",
                "client",
                "site",
                "contact",
                "category__parent",
                "team",
                "assignee",
                "created_by",
                "problem_reason",
            )
            .get(pk=pk)
        )
    except ServiceRequest.DoesNotExist:
        raise Http404("No such ticket.") from None


def _record_url(request_obj, list_query=""):
    url = reverse("desk:request-detail", args=[request_obj.pk])
    return f"{url}?{urlencode({'list': list_query})}" if list_query else url


def _entry_url(request_obj, list_query=""):
    url = reverse("desk:request-entry", args=[request_obj.pk])
    return f"{url}?{urlencode({'list': list_query})}" if list_query else url


# A request page carries the queue it was opened from up to this length (a long search typed in
# another script); a longer value is not carried at all, because a cut one would name another list.
LIST_LIMIT = 4000


def _back(request):
    """The list query string the request page was opened from (kept through its forms): "" for
    one that is too long or has too many parameters, so nothing on the page carries it on."""
    value = request.GET.get("list") or request.POST.get("list") or ""
    return value if len(value) <= LIST_LIMIT and _list_params(value) is not None else ""


# In a request page's `list` value, the sort the queue showed (_queue_list); the queue itself
# takes no parameter of that name.
SHOWN_ORDER = "order"


def _list_params(list_query):
    """The parameters of a `list` value, or None when those other than `order` are more than a
    request may carry (DATA_UPLOAD_MAX_NUMBER_FIELDS): the queue's own address was accepted, so
    its links open too, and the address a way back sends (without `order`) is accepted again. An
    address from before the order was carried may repeat a typed `order`; reading stops at twice
    the limit."""
    limit = settings.DATA_UPLOAD_MAX_NUMBER_FIELDS
    query = QueryDict(mutable=True)
    try:
        pairs = parse_qsl(
            list_query,
            keep_blank_values=True,
            encoding=query.encoding,
            max_num_fields=None if limit is None else 2 * limit,
        )
    except ValueError:
        return None
    others = sum(1 for key, _value in pairs if key != SHOWN_ORDER)
    if limit is not None and others > limit:
        return None
    for key, value in pairs:
        query.appendlist(key, value)
    return query


def _queue_list(request, sort):
    """The `list` value the queue gives its request pages and Save view: what the person chose on
    its address, without the values added from their saved settings (core.grids.chosen_query),
    and the order it showed. The way back to the queue sends only the choices, so it never saves
    again a sort or page size another tab has changed since; previous, next and a saved view keep
    the order shown, which a queue opened with nothing chosen also has."""
    query = chosen_query(request)
    query[SHOWN_ORDER] = sort
    return query.urlencode()


def _queue_address(list_query):
    """The queue's address as the person chose it: the `list` value without the order shown."""
    query = _list_params(list_query) or QueryDict(mutable=True)
    query.pop(SHOWN_ORDER, None)
    return query


def _queue_in_order(list_query):
    """The queue's query in the order it showed, or None for a value with too many parameters:
    for previous, next and a saved view. A sort the queue offers is the one it showed, so it is
    kept; otherwise the order shown replaces it. A value from before the order was carried (a page
    opened earlier) is the queue's full address, which an `order` typed into that address changes
    only where it carried no sort the queue offers."""
    query = _list_params(list_query)
    if query is None:
        return None
    order = query.pop(SHOWN_ORDER, None)
    if order and query.get("sort", "").removeprefix("-") not in COLUMNS:
        query["sort"] = order[-1]
    return query


def _queue_url(list_query):
    """The way back from a request page to the queue it was opened from."""
    query = _queue_address(list_query).urlencode()
    return f"{reverse('desk:request-list')}?{query}" if query else reverse("desk:request-list")


def _after_change(request, request_obj, *, anchor=""):
    """A staff action or a rule it triggered can move a ticket outside the actor's scope."""
    queue = _back(request)
    if not staff_requests(request.user).filter(pk=request_obj.pk).exists():
        messages.info(request, f"{request_obj.number} is now outside what you can see.")
        return redirect(_queue_url(queue))
    return redirect(_record_url(request_obj, queue) + anchor)


# ------------------------------------------------------------------------------ the list


def _view_picker(user, current_view, current_saved, now, *, saved_limit=None):
    """The same links and counts feed the context column, Views and the Workspace menu."""
    saved = [
        {
            "group": gettext("Saved views"),
            "label": view.name,
            "url": _saved_url(view),
            "note": view.get_shared_with_display() if view.shared_with != "private" else "",
            "own": view.owner_id == user.pk,
            "current": current_saved == str(view.pk),
            "view": view,
        }
        for view in saved_views.visible_views(user)[:saved_limit]
    ]
    selected = any(item["current"] for item in saved)
    views = [
        {
            "key": key,
            "label": label,
            "url": f"{reverse('desk:request-list')}?view={key}",
            "current": not selected and key == current_view,
        }
        for key, (label, _) in SYSTEM_VIEWS.items()
    ]
    totals = queue_counts(user, [_saved_filters(item["view"]) for item in saved], now)
    for item, total in zip(views + saved, totals, strict=True):
        item["count"] = total
    return views, saved


def _recent_menu_tickets(user):
    """Only the reader's own staff browser opens that still have ordinary ticket access."""
    reads = AccessRecord.objects.filter(
        account_id=user.pk,
        capacity=AccessCapacity.LABORATORY,
        kind=AccessKind.TICKET,
        emergency_use_id__isnull=True,
        assistant_connection_id__isnull=True,
    ).order_by("-occurred_at", "-pk")
    # Walk this account's history newest first. Keep just the latest eligible open per ticket
    # and look up its number within the current scope before limiting the result to three links.
    latest = reads.filter(ticket_id=OuterRef("ticket_id")).values("pk")[:1]
    number = staff_requests(user).filter(pk=OuterRef("ticket_id")).values("number")
    return (
        reads.filter(pk=Subquery(latest))
        .annotate(number=Subquery(number))
        .filter(number__isnull=False)
        .values("ticket_id", "number")[:3]
    )


@transaction.non_atomic_requests
@never_cache
@login_required
@require_GET
def menu_workspace(request):
    """Ticket links for the open Workspace menu, checked and drawn in one reading."""
    # A different account may have signed in since this tab opened.
    if request.headers.get("X-VR-User") != str(request.user.pk):
        raise PermissionDenied
    with one_reading():
        user = reading_account(request)
        require_staff(user)
        queues, saved = _view_picker(user, "", "", timezone.now(), saved_limit=5)
        common = {"my-open", "unassigned", "my-teams", "overdue", "all"}
        return render(
            request,
            "desk/menu_workspace.html",
            {
                "queues": [item for item in queues if item["key"] in common],
                "saved_views": saved,
                "recent": _recent_menu_tickets(user),
            },
        )


def _saved_filters(view):
    """What the link opens, as strings. Old views can refer to a retired system view,
    which the list redirects to its default, or contain filters the list no longer offers."""
    if not isinstance(view.filters, dict):
        return {"view": "all", "status": "invalid"}
    params = {name: str(value) for name, value in view.filters.items() if name in SAVED_FILTERS}
    params.setdefault("view", "all")
    if params["view"] not in SYSTEM_VIEWS:
        params["view"] = DEFAULT_VIEW
    return params


def _saved_url(view):
    """A saved view's address: its stored view (else all) and filters. Its order is applied by
    the list (request_list), not sent as a sort, so opening it saves no sort for the person."""
    params = {**_saved_filters(view), "saved": view.pk}
    return f"{reverse('desk:request-list')}?{urlencode(params)}"


@transaction.non_atomic_requests  # let the redraw open its own snapshot under ATOMIC_REQUESTS
@login_required
def request_list(request):
    user = request.user
    require_staff(user)
    # The open pane belongs only to this address. Never carry it into a filter, a sort,
    # a bulk action or the ticket's queue. The detail view alone reads and records the ticket.
    if "ticket" in request.GET:
        request.GET = request.GET.copy()
        request.GET.pop("ticket")
    if request.method == "POST":
        drop_unchosen(request)  # as the list middleware does for a GET of the same address
    current_view = request.GET.get("view") or DEFAULT_VIEW
    if current_view not in SYSTEM_VIEWS:
        # An unknown view (an old bookmark) opens the default one rather than an empty list.
        params = chosen_query(request)  # not the values added from saved settings
        params.pop("view")
        return redirect(f"{reverse('desk:request-list')}?{params.urlencode()}")
    bulk_form = None
    selected_rows = set()
    if request.method == "POST":
        bulk_form = BulkForm(request.POST, auto_id="bulk_%s")
        _apply_bulk(request, bulk_form)
        if not bulk_form.errors:
            # The address the form posted to: what the person chose, which the list's saved page
            # size and sort complete on arrival as they stand then.
            chosen = chosen_query(request).urlencode()
            return redirect(f"{request.path}?{chosen}" if chosen else request.path)
        # Row values include the displayed revision. A changed ticket is never silently
        # selected at its new revision. The refreshed list still enforces visibility.
        selected_rows = set(request.POST.getlist("requests"))
        for error in bulk_form.non_field_errors():
            messages.error(request, error)
    # Start after any refused bulk change. A simultaneous edit or membership change will
    # appear in both counts and rows on the next visit, never in only one of them here.
    with one_reading():
        require_staff(reading_account(request))
        if bulk_form is None:
            bulk_form = BulkForm(auto_id="bulk_%s")
        else:
            apply_saved_grid(request)
            bulk_form.refresh_choices()
        return _request_list_page(request, current_view, bulk_form, selected_rows)


def _request_list_page(request, current_view, bulk_form, selected_rows):
    user = request.user
    now = timezone.now()
    views, saved = _view_picker(user, current_view, request.GET.get("saved", ""), now)
    active_view = next((item for item in saved if item["current"]), None)
    named = active_view["view"].sort if active_view else ""
    if named.removeprefix("-") not in COLUMNS:
        named = ""  # no order of its own, or one the list no longer offers: the person's applies
    inherited = getattr(request, "vr_saved_params", set())
    if named and ("sort" not in request.GET or "sort" in inherited):
        # A saved view opens in its own order unless the person chose one on this page. That
        # order is the view's, not the person's choice: it is neither saved for them (it is not
        # on the address) nor re-sent by the list's links, which keep `saved`, so it applies again.
        params = request.GET.copy()
        params["sort"] = named
        request.GET = params
        request.vr_saved_params = {*inherited, "sort"}
    title = active_view["label"] if active_view else SYSTEM_VIEWS[current_view][0]
    clear_url = (
        active_view["url"] if active_view else f"{reverse('desk:request-list')}?view={current_view}"
    )
    baseline = _saved_filters(active_view["view"]) if active_view else {}
    refined = any(
        request.GET.get(name, "") != baseline.get(name, "")
        for name in SAVED_FILTERS
        if name != "view"
    ) or bool(active_view and current_view != baseline.get("view", "all"))
    try:
        shown_sort = GridRequest.parse(request.GET, COLUMNS, DEFAULT_SORT).sort
    except ValueError:
        shown_sort = DEFAULT_SORT  # list_response refuses the page size and draws no rows
    more = (*LOCATION_FILTERS, *MORE) if bulk_form.locations else MORE
    if (bulk_form.locations and additional_laboratories().exists()) or any(
        name in request.GET for name in DAY_FILTERS
    ):
        more = (*more, *DAY_FILTERS)
    return list_response(
        request,
        **list_query(user, now=now),
        columns=grouped_columns(request.GET.get("group_by")),
        default_sort=DEFAULT_SORT,
        template="desk/request_list.html",
        title=title,
        inline=INLINE,
        more=more,
        placeholder="Number, subject, organization, contact or reference",
        extra={
            "can_export": not is_system_account(user),
            "export_queue": queue_token(
                request.GET,
                user,
                current_view,
                shown_sort,
                active_view["view"] if active_view else None,
            ),
            "context_items": views + saved,
            "context_label": gettext("Queues"),
            "counted_at": now,
            "views": views,
            "saved_views": saved,
            "current_view": current_view,
            "view_description": SYSTEM_VIEWS[current_view][1],
            "bulk_form": bulk_form,
            "locations": bulk_form.locations,
            "group_by": request.GET.get("group_by"),
            "selected_rows": selected_rows,
            "clear_url": clear_url,
            "refined": refined,
            # Clear all also when a saved view's filters or order were changed on the page: a
            # sort chosen there other than the view's own order.
            "restorable": refined
            or bool(active_view and "sort" in chosen_query(request) and shown_sort != named),
            "list_query": _queue_list(request, shown_sort),
            "chosen_query": chosen_query(request).urlencode(),  # the bulk form's address
        },
    )


def _safe_next(request, fallback):
    target = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(target, {request.get_host()}, request.is_secure()):
        return target
    return fallback


def _apply_bulk(request, form):
    # Each selected row posts "<id>:<revision>", the revision the list showed;
    # a selection without its revision is refused by the service as out of date.
    selected = {}
    for value in request.POST.getlist("requests"):
        pk, _, revision = value.partition(":")
        selected[pk] = revision or None
    if not form.is_valid():
        return
    data = form.cleaned_data
    try:
        if data["action"] == "assign":
            count = services.bulk_assign(
                actor=request.user,
                selected=selected,
                team=data["team"],
                assignee=data["assignee"],
                reason=data.get("reason", ""),
            )
        elif data["action"] == "status":
            count = services.bulk_status(
                actor=request.user, selected=selected, status=data["status"]
            )
        else:
            count = services.bulk_close(actor=request.user, selected=selected)
    except ServiceRequest.DoesNotExist:
        # A selected ticket left the actor's scope while the change waited for its locks.
        form.add_error(
            None,
            "A selected ticket is no longer open to you. Nothing was changed; reload the list.",
        )
    except PermissionDenied as exc:
        if not _still_staff(request.user):
            raise  # no longer staff: 403, no list drawn again
        form.add_error(None, " ".join(getattr(exc, "messages", [str(exc)])))
    except (ValidationError, ValueError) as exc:
        form.add_error(None, " ".join(getattr(exc, "messages", [str(exc)])))
    else:
        messages.success(request, f"{count} ticket{'s' if count != 1 else ''} changed.")


@login_required
@require_POST
def request_bulk(request):
    """Accept forms opened before the list itself handled bulk corrections."""
    require_staff(request.user)
    form = BulkForm(request.POST)
    _apply_bulk(request, form)
    for errors in form.errors.values():
        messages.error(request, " ".join(errors))
    return redirect(_safe_next(request, reverse("desk:request-list")))


def _category_terms_refused(exc):
    """Whether create_request refused because the category changed since the page was drawn."""
    return terms.CHANGED in getattr(exc, "message_dict", {}).get("category", [])


def _terms_match(category, value):
    """Whether the posted category terms still describe `category` as it is now."""
    try:
        terms.check(category, value)
    except ValidationError:
        return False
    return True


def _ascii_digits(raw):
    """Whether `raw` is a record id (core.ids.ascii_digits: ASCII digits, bounded; reviews 5
    and 8)."""
    return ascii_digits(raw)


# ------------------------------------------------------------------------------ Find


FIND_LIMIT = 200  # characters of search text Find reads


def _number(term):
    digits = term.upper().removeprefix("REQ-").lstrip("0")
    return whole_number(digits)


@login_required
@require_GET
def request_find(request):
    """One search box (the top bar's lookup and the phone bar's Find): a request number opens it;
    otherwise requests matching the text, the organization or contact, requests carrying a
    matching identifier, and matching client organizations."""
    user = request.user
    typed = request.GET.get("q", "")
    term = typed.strip()
    # Longer text, as typed, is refused, not cut short: a shortened term could match something else.
    errors = [f"Use at most {FIND_LIMIT} characters."] if len(typed) > FIND_LIMIT else []
    visible = staff_requests(user)
    results, identifier_ids, organizations = [], [], []
    restricted = None  # a restricted ticket by its number, offered to open by emergency access
    if term and not errors:
        organizations = (
            staff_clients(user)
            .filter(
                Q(name__icontains=term)
                | Q(account_number__icontains=term)
                | Q(email__icontains=term)
                | Q(phone__icontains=term)
                | Q(city__icontains=term)
            )
            .order_by("-is_active", "name")[:20]
        )
        number = _number(term)
        # A number opens the ticket, a restricted one opened by emergency access included.
        if number is not None and openable_requests(user).filter(pk=number).exists():
            return redirect("desk:request-detail", pk=number)
        if number is not None and emergency.may_offer_opening(user, number):
            restricted = emergency_requests(user).only("pk", "number").filter(pk=number).first()
        identifier_ids = [
            pk for pk in request_ids_for_identifier(user, term) if visible.filter(pk=pk).exists()
        ]
        text = Q()
        for field in SEARCH_FIELDS:
            text |= Q(**{f"{field}__icontains": term})
        results = (
            base_queryset(user)
            .filter(text | Q(pk__in=identifier_ids))
            .order_by("-updated_at", "-pk")[:50]
        )
    return render(
        request,
        "desk/find.html",
        {
            "page_title": "Find tickets",
            "q": typed if errors else term,  # refused text stays as typed, to be corrected
            "errors": errors,
            "results": results,
            "identifier_ids": set(identifier_ids),
            "organizations": organizations,
            "restricted": restricted,
            "minutes": emergency.MINUTES,
        },
    )


# ------------------------------------------------------------------------------ new request

# What a new ticket keeps across a sign-out by a session limit (accounts.kept), as one copy: the
# ticket's own fields (the organization, site and contact by id), the ticket form chosen and that
# form's fields. Its marker is drawn in the category section, so that it is drawn again with the
# ticket form's fields whenever the category or the form changes (desk/_category_section.html).
KEEP_NEW_TICKET = "staff-ticket"


def _drawn_in_one_reading(request, draw):
    """Draw a page in one reading (core.concurrency.one_reading), with the account read in it, so
    that everything it shows comes from one moment; once more in a new reading when PostgreSQL
    refuses a lock the drawing takes on a row changed since the reading began (a ticket form's
    definition is read with share locks). The first attempt's work, a copy of kept typing taken
    included, is rolled back with it."""
    for attempt in (1, 2):
        try:
            # The savepoint rolls the take back also inside a transaction already (a test).
            with one_reading(), transaction.atomic():
                require_staff(reading_account(request))
                return draw()
        except OperationalError as error:
            if attempt == 2 or not kept._serialization_refusal(error):
                raise
    raise AssertionError("not reached: the second attempt returns or raises")


@transaction.non_atomic_requests  # one_reading opens its own transaction (ATOMIC_REQUESTS)
@login_required
def request_create(request):
    require_staff(request.user)
    initial = {}
    if client_id := request.GET.get("client"):
        initial["client"] = client_id

    # Drawn in one reading with the take of what a session limit kept of this page, so that the
    # page tells one story and a page that fails to draw leaves the copy to the next one. The form
    # is built in the reading (its assignment choices are read there).
    def draw():
        return _new_ticket_page(
            request, RequestCreateForm(user=request.user, initial=initial), None
        )

    if request.method != "POST" or not (request.POST or request.FILES):
        return _drawn_in_one_reading(request, draw)
    if connection.settings_dict.get("ATOMIC_REQUESTS"):
        # A save keeps the request's transaction the deployment asked for (the view is not
        # atomic so that the page drawn by GET has a reading of its own).
        with transaction.atomic():
            return _create_posted(request, initial)
    return _create_posted(request, initial)


def _intake_categories(user):
    categories = RequestCategory.objects.filter(parent__isnull=False)
    if not allows_privacy_intake(user):
        categories = categories.exclude(preset="privacy")
    return categories


def _create_posted(request, initial):
    """request_create for a submitted form: created, or drawn again with what was posted."""
    form = RequestCreateForm(request.POST, request.FILES, user=request.user, initial=initial)
    # A request form's own fields (request_forms): validated with the form, saved in the
    # creation's transaction through on_created. Imported here: desk models never import it.
    from request_forms.intake import bound_intake, saver
    from request_forms.services import FORM_CHANGED, NOT_OFFERED, is_form_changed

    intake = None
    if request.method == "POST":
        posted = (
            _intake_categories(request.user)
            .filter(
                pk=int(request.POST["category"])
                if _ascii_digits(request.POST.get("category"))
                else 0,
            )
            .first()
        )
        intake = bound_intake(posted, request.POST, request.user)
    form_valid = request.method == "POST" and form.is_valid()
    if intake is not None and "client" in getattr(form, "cleaned_data", {}):
        # Recheck the offer against the organization the ticket will have, including a site or
        # contact's organization, even when another field prevents the form from saving.
        intake.check_offer(form.cleaned_data["client"])
    intake_valid = intake is None or intake.is_valid()
    form_changed = intake is not None and intake.definition_changed
    if form_valid and intake_valid:
        data = form.cleaned_data
        try:
            # The acting account first (accounts.acting), then the named assignee's rows
            # (services.hold_intake_assignee), then the request form's locks, in the creating
            # transaction: one lock order for every capture (request_forms.definition).
            with transaction.atomic():
                hold_actor(request.user)
                held = None
                if intake is not None:
                    held = services.hold_intake_assignee(
                        team=data.get("team"),
                        assignee=data.get("assignee"),
                        category=data["category"],
                    )
                    intake.lock()
                created = create_request_with_files(
                    files=data.get("files") or [],
                    actor=request.user,
                    category=data["category"],
                    subject=data["subject"],
                    first_entry_kind=data["first_entry_kind"],
                    first_entry_body=data["body"],
                    channel=data["channel"],
                    client=data.get("client"),
                    site=data.get("site"),
                    country=data.get("country", ""),
                    contact=data.get("contact"),
                    reported_by=data.get("reported_by", ""),
                    priority=data.get("priority") or None,
                    team=data.get("team"),
                    assignee=data.get("assignee"),
                    client_reference=data.get("client_reference", ""),
                    on_created=saver(intake, request.user) if intake is not None else None,
                    held_assignee=held,
                    # What the category section told the person: refused if the
                    # category's protection or routing changed since; missing counts as changed.
                    drawn_terms=request.POST.get(terms.FIELD, ""),
                )
        except ValidationError as exc:
            if intake is not None and is_form_changed(exc):
                form_changed = True
            elif intake is not None and getattr(exc, "code", None) == "not_offered":
                # The organization changed type before its lock. Refuse on the picker once.
                intake.withdraw(NOT_OFFERED)
            elif intake is not None and _category_terms_refused(exc):
                # The desk's own check noticed the category changed: its message stands, and the
                # request form is drawn fresh with it, so the next submit carries current values.
                _errors(form, exc)
                intake.refresh()
            elif intake is not None and hasattr(exc, "message_dict"):
                keys = {f.key for f in intake.template_fields}
                exc_fields = {k: v for k, v in exc.message_dict.items() if k in keys}
                if exc_fields:
                    intake.add_value_errors(ValidationError(exc_fields))
                rest = {k: v for k, v in exc.message_dict.items() if k not in keys}
                if rest:
                    _errors(form, ValidationError(rest))
            else:
                _errors(form, exc)
        else:
            messages.success(request, f"Ticket {created.number} logged.")
            if staff_requests(request.user).filter(pk=created.pk).exists():
                return redirect("desk:request-detail", pk=created.pk)
            return redirect("desk:request-list")  # routed to a restricted team
    if form_changed:
        # The request form changed or was retired since the page was drawn, whichever layer
        # noticed: drawn fresh from its current definition with none of its answers, or not at
        # all when it left the category (request_forms reviews 6 and 7). One message: the
        # desk's own when the category changed, the picker's when the form left it.
        intake.refresh()
        if not _terms_match(intake.category, request.POST.get(terms.FIELD, "")):
            form.add_error("category", terms.CHANGED)
        elif intake.values_form is not None:
            messages.error(request, FORM_CHANGED)
    return _new_ticket_page(request, form, intake)


def _new_ticket_page(request, form, intake):
    """The New ticket page: `form` as posted, or unbound with what a session limit kept of the
    page given back (accounts.kept): taken first, because its category, organization and ticket
    form decide what else the page draws, then drawn in every part of the form."""
    from request_forms.intake import PICKER, slot

    taken = None
    query = request.GET if request.method == "GET" else request.POST
    if not form.is_bound:
        taken = kept.take(request, KEEP_NEW_TICKET)
        if taken is not None:
            kept.draw(form, taken)  # the category and organization, as still offered
            picked = taken.values.get(PICKER)
            query = {name: form[name].value() or "" for name in form.kept_fetched}
            if isinstance(picked, str):
                query[PICKER] = picked
    chosen = form["category"].value()
    category = (
        _intake_categories(request.user).filter(pk=chosen).select_related("default_team").first()
        if _ascii_digits(chosen)
        else None
    )
    if intake is not None and category is not None and intake.category.pk == category.pk:
        # One object for the guidance, the category terms and the request form's token, so the
        # page tells one story and a second submit is accepted.
        category = intake.category
    # The ticket form slot as drawn (request_forms.intake.slot), kept as part of the ticket.
    drawn = slot(category, request.user, intake=intake, query=query)
    contents = kept.prepare(request, kept.Parts(form, *drawn), KEEP_NEW_TICKET, taken=taken)
    response = render(
        request,
        "desk/request_form.html",
        {
            "page_title": "New ticket",
            "form": form,
            "category": category,
            "category_terms": terms.drawn([category]),
            "data": request.POST if request.method == "POST" else QueryDict(),
            "intake_values": intake,
            "intake_drawn": drawn,
            "kept": contents,
            "submit_label": "Log ticket",
            "cancel_url": reverse("desk:request-list"),
            "crumbs": [("Tickets", reverse("desk:request-list")), ("New ticket", None)],
        },
    )
    # Never cached, whatever the form: a refused page shows typed values again, patient
    # information included, and whether a field holds it may have changed since it was drawn.
    add_never_cache_headers(response)
    return response


@transaction.non_atomic_requests  # its definition locks end with the read (ATOMIC_REQUESTS)
@never_cache  # it carries a request form's controls and token, drawn from one reading
@login_required
@require_GET
def category_guidance(request):
    """HTMX partial: the section after the category on the new-request form (its guidance and
    the request type's own fields), for the chosen category. Not drawn in one reading: a ticket
    form's definition is read under share locks that a change of the form waits for, so they are
    released once it is read; the picker lists the forms as read after it
    (request_forms.intake.slot), so the picker and the fields agree."""
    require_staff(request.user)
    from request_forms.intake import slot

    raw = request.GET.get("category", "")
    category = (
        _intake_categories(request.user)
        .filter(pk=int(raw) if _ascii_digits(raw) else 0)
        .select_related("default_team")
        .first()
    )
    drawn = slot(category, request.user, query=request.GET)
    choice_cleared = bool(category and request.GET.get("request_form") and drawn[1] is None)
    # The section carries the page's keep marker, drawn again with the ticket form's fields; a
    # section never gives a copy back (accounts.kept).
    form = RequestCreateForm(user=request.user)
    contents = kept.prepare(
        request,
        kept.Parts(form, *drawn),
        KEEP_NEW_TICKET,
        give=False,
    )
    return render(
        request,
        "desk/_category_section.html",
        {
            "form": form,
            "category": category,
            "category_terms": terms.drawn([category]),
            "data": QueryDict(),
            "choice_cleared": choice_cleared,
            "intake_drawn": drawn,
            "kept": contents,
        },
    )


# ------------------------------------------------------------------------------ request page


def _neighbours(user, request_obj, list_query):
    params = _queue_in_order(list_query) if list_query else None
    if params is None:
        return None, None
    ids = list(ordered_requests(user, params).values_list("pk", flat=True)[:NEIGHBOUR_WINDOW])
    if request_obj.pk not in ids:
        return None, None
    index = ids.index(request_obj.pk)
    previous = ids[index - 1] if index > 0 else None
    following = ids[index + 1] if index + 1 < len(ids) else None
    return previous, following


def _placement(ticket):
    """Display only the original team and rule label, never the conditions or answers."""
    return (
        services.placement_runs([ticket])
        .select_related("team", "revision")
        .only("team__name", "revision__name", "revision__number")
        .first()
    )


def _detail_context(request, request_obj, composer=None):
    user = request.user
    # Also drawn by a refused change posted from this page: the help is this page's.
    request.documentation_page = ("desk:request-detail", {"pk": request_obj.pk})
    list_query = _back(request)
    clock = getattr(request_obj, "clock", None)
    audience_count = portal_audience(request_obj).count()
    review = getattr(request_obj, "complaint_review", None)
    # One decision on the review's independence for the whole page: its notice, the Review action
    # and the record's controls agree.
    counts = services.review_counts(request_obj, review)
    previous, following = _neighbours(user, request_obj, list_query)
    closed = request_obj.status == Status.CLOSED
    active_handover = request_obj.status in services.ENTRY_STATUSES
    if composer is None:
        composer = EntryForm(
            actor=user,
            ticket=request_obj,
            closed=closed,
            initial={
                "kind": EntryKind.REPLY if audience_count and not closed else EntryKind.NOTE,
                "expected_revision": request_obj.revision,
            },
        )
    if closed or request_obj.status == Status.RESOLVED:
        # The page offers no status change then (desk/request_detail.html), also when it draws a
        # refused entry again, so typing kept across a sign-out with one says it could not be put
        # back and the form's keep marker does not name it (accounts.kept).
        composer.fields.pop("new_status", None)
    if not active_handover:
        composer.fields.pop("handover", None)
    supervisor = is_supervisor(user)
    # Emergency access in force for this reader, or offered (desk.emergency). A restricted ticket
    # opened by emergency access is drawn with nothing to change (`read_only`).
    from approvals import eligibility, work
    from approvals.selectors import overall_state

    from .fulfilment import staff_fulfilment
    from .supply_stock import ticket_stock_lines

    emergency_state = emergency.ticket_state(user, request_obj)
    work_only = getattr(request_obj, "work_only", False)
    read_only = emergency_state["opened"] is not None or work_only
    is_member = not read_only and request_obj.team.memberships.filter(user=user).exists()
    show_pending_handovers = active_handover and is_member
    ordinary = staff_requests(user)
    continuing, duplicates = duplicate_links(
        request_obj, ordinary.none() if read_only else ordinary
    )
    entries = with_files(
        with_assistant_names(request_obj.entries)
        .select_related("author", "withdrawn_by")
        .order_by("-created_at", "-pk")
    )
    if read_only:
        entries = entries.exclude(event_action__in=("pickup_changed", "pickup_missed"))
    else:
        entries = entries.select_related("shift_handover__ending__actor")
    entries = describe(visible_entries(entries, duplicates))
    pending_handover_id = (
        next(
            (
                entry.pk
                for entry in entries
                if (handover := getattr(entry, "shift_handover", None))
                and not hasattr(handover, "ending")
            ),
            None,
        )
        if show_pending_handovers
        else None
    )
    is_following, follow_version = False, 0
    ticket_tags = []
    if not read_only:
        from .following import describe_mentions, follow_state
        from .tagging.models import tags_for_ticket

        composer.fields["worked_on"].widget.zone = work_zone(request_obj)
        try:
            is_following, follow_version = follow_state(user, request_obj)
        except ServiceRequest.DoesNotExist:
            raise Http404("No such ticket.") from None
        describe_mentions(user, request_obj, entries)
        ticket_tags = list(tags_for_ticket(request_obj))
    locations = locations_enabled()
    approval_steps = (
        work.steps(user, request_obj, emergency=bool(emergency_state["opened"]))
        if getattr(request_obj, "has_approvals", True)
        else []
    )
    fulfilment = None if read_only else staff_fulfilment(actor=user, request=request_obj)
    return {
        **_nonconformance_context(request, request_obj),
        "can_access_privacy": not read_only
        and modules.enabled_for(request, "privacy")
        and ordinary.filter(patient_grant(user.pk), pk=request_obj.pk).exists(),
        "emergency": emergency_state,
        "can_request_approval": not read_only
        and request_obj.client_id is not None
        and eligibility.can_request_change(user, request_obj),
        "approval_steps": approval_steps,
        "approval_state": overall_state(step.attempt.current.state for step in approval_steps),
        "locations": locations,
        "placement": _placement(request_obj) if locations else None,
        "placement_correction": placement_correction(request_obj, entries)
        if locations and not closed
        else "",
        "work_only": work_only,
        "read_only": read_only,
        "can_export_ticket": not read_only and not is_system_account(user),
        "is_following": is_following,
        "follow_version": follow_version,
        "ticket_tags": ticket_tags,
        "pickup": None if read_only else staff_pickup(actor=user, ticket=request_obj),
        "fulfilment": fulfilment,
        "stock_lines": ticket_stock_lines(actor=user, ticket=request_obj, lines=fulfilment.lines)
        if fulfilment
        else [],
        "uses_problem_reasons": request_obj.category.key in PROBLEM_REASON_CATEGORIES,
        "time_worked": None if read_only else time_summary(request_obj, user, supervisor),
        "page_title": f"{request_obj.number} {request_obj.subject}",
        "req": request_obj,
        "entries": entries,
        "clocks": clock_parts(clock) if clock else [],
        "audience_count": audience_count,
        "composer": composer,
        "ticket_pane": request.headers.get("X-VR-Ticket-Pane") == "1",
        "review": review,
        "review_counts": counts,
        "review_refusal": services.review_refusal(user, request_obj, review, counts=counts)
        if request_obj.is_complaint
        else "",
        # The record can change until a review that still counts (desk.services._complaint_record).
        "can_record_complaint": request_obj.is_complaint
        and (supervisor or user.pk == request_obj.assignee_id)
        and not counts,
        "is_supervisor": supervisor,
        "is_member": is_member,
        "is_closed": closed,
        "show_pending_handovers": show_pending_handovers,
        "pending_handover_id": pending_handover_id,
        "composer_title": "Add an internal note" if closed else "Reply or add a note",
        # Carries the queue in its address too: a refused entry is drawn at it, and signing in
        # again from there returns to it (request_entry sends a GET on to the ticket).
        "composer_action": _entry_url(request_obj, list_query),
        "list_query": list_query,
        "list_url": _queue_url(list_query),
        "previous_url": _record_url(ServiceRequest(pk=previous), list_query) if previous else "",
        "next_url": _record_url(ServiceRequest(pk=following), list_query) if following else "",
        "can_mark_duplicate": not read_only
        and not duplicates
        and services.can_mark_duplicate(request_obj),
        "continuing": continuing,
        "duplicates": duplicates.values(),
        "follow_ups": ordinary.filter(follow_up_of=request_obj).order_by("pk"),
        "follow_up_of": ordinary.filter(pk=request_obj.follow_up_of_id).first()
        if request_obj.follow_up_of_id
        else None,
    }


def _nonconformance_context(request, request_obj):
    """The optional nonconformance module on a ticket's pages, from one check of the switch.

    The record opened from a complaint is part of the complaint's record, so its number shows
    whether the module is on or off (as a link only while it is on); opening it advances the
    ticket's revision, so a form drawn before cannot save over it. The records linked to the
    ticket, the Open nonconformance action and every link show only while the module is on."""
    # Imported here: the desk works with every optional module off (core.modules).
    from nonconformance import selectors as nonconformance_selectors
    from nonconformance.models import Nonconformance

    module_on = nonconformance_selectors.module_on_for(request.user, request)
    opened = (
        Nonconformance.objects.filter(source_request=request_obj).first()
        if request_obj.is_complaint
        else None
    )
    return {
        "nonconformance_module": module_on,
        "nonconformance_opened": opened,
        "nonconformances": (
            list(nonconformance_selectors.linked_records(request_obj)) if module_on else []
        ),
    }


@transaction.non_atomic_requests  # one_reading opens its own transaction (ATOMIC_REQUESTS)
@login_required
def request_detail(request, pk):
    # One reading for the access check and the whole page, drawing included: every form on it
    # carries the revision of the timeline, details and links it shows, so a change committed
    # while the page is drawn is either shown with its revision or not at all.
    # A restricted ticket the reader opened with emergency access is drawn too, with nothing to
    # change, and its access record names the use (desk.emergency.opening).
    with one_reading():
        request_obj = _openable_or_404(reading_account(request), pk)
        context = _detail_context(request, request_obj)
        response = render(request, "desk/request_detail.html", context)
        opened = context["emergency"]["opened"]
        access.note(
            request,
            AccessKind.TICKET,
            ticket_id=request_obj.pk,
            emergency_use=opened.pk if opened is not None else None,
        )
    # Never kept by a shared cache. accounts.sessions also marks it no-store, as every answer to
    # a signed-in session; a browser that restores it from its history anyway shows a revealed
    # key masked again (static/js/app.js, e2e/test_links_journey.py).
    patch_cache_control(response, private=True)
    return response


@transaction.non_atomic_requests  # for_ticket opens its own reading
@never_cache
@login_required
@require_GET
def request_templates(request, pk):
    """Offer names for this entry kind, or expand one selection against a fresh reading."""
    from .reply_templates.selectors import for_ticket

    # A different account may have signed in since the composer opened in this tab.
    if request.headers.get("X-VR-User") != str(request.user.pk):
        raise PermissionDenied
    query = request.GET
    revision = whole_number(query.get("expected_revision"))
    selected = whole_number(query.get("template"))
    version = whole_number(query.get("revision"))
    selecting = "template" in query or "revision" in query
    if not revision or (selecting and not (selected and version)):
        return HttpResponseBadRequest()
    try:
        choices = for_ticket(
            actor=request.user,
            ticket_id=pk,
            kind=query.get("kind"),
            expected_revision=revision,
            template_id=selected,
        )
    except ServiceRequest.DoesNotExist:
        raise Http404("No such ticket.") from None
    except ValidationError as exc:
        return JsonResponse({"error": exc.messages[0]}, status=400)
    if selected:
        if not choices or choices[0]["revision"] != version:
            raise Http404("Template unavailable.")
        return JsonResponse({"text": choices[0]["text"]})
    return JsonResponse(
        {
            "templates": [
                {
                    "id": str(item["id"]),
                    "revision": item["revision"],
                    "name": item["name"],
                    "team": item["team"],
                }
                for item in choices
            ]
        }
    )


@transaction.non_atomic_requests  # the service opens its own; the redraw its own reading
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def request_entry(request, pk):
    if request.method != "POST":
        # A refused entry is drawn at this address; signing in again from it (the sign-in page
        # returns to the address on screen) opens the ticket, which checks its own access, with
        # the queue it was opened from.
        return redirect(_record_url(ServiceRequest(pk=pk), _back(request)))
    request_obj = _request_or_404(request.user, pk)
    form = EntryForm(
        request.POST,
        request.FILES,
        actor=request.user,
        ticket=request_obj,
        closed=request_obj.status == Status.CLOSED,
    )
    if form.is_valid():
        data = form.cleaned_data
        no_audience = data["kind"] == EntryKind.REPLY and not portal_audience(request_obj).exists()
        try:
            entry = add_entry_with_files(
                files=data.get("files") or [],
                actor=request.user,
                request=request_obj,
                kind=data["kind"],
                body=data["body"],
                expected_revision=data["expected_revision"],
                contact=form.contact(),
                work_time=form.work_time(),
                new_status=data["new_status"] or None,
                mention_ids=data["mentions"],
                handover=data["handover"],
            )
        except ServiceRequest.DoesNotExist:
            raise Http404("No such ticket.") from None  # left the actor's scope meanwhile
        except ValidationError as exc:
            _errors(form, exc)
        else:
            label = {"reply": "Reply sent", "note": "Note added", "contact": "Contact logged"}
            if no_audience:
                label[entry.kind] = "Reply recorded. No portal account can see this ticket"
            messages.success(request, label[entry.kind] + ".")
            return _after_change(request, request_obj)
    # Scope again before anything about the request is rendered: it may have left the actor's
    # scope while the form was validated. Drawn from one reading, like the page.
    with one_reading():
        request_obj = _request_or_404(reading_account(request), pk)
        if request_obj.status == Status.CLOSED:
            form.offer_note_only()  # closed meanwhile: as the page shows it
        form.refresh_mentions(request.user, request_obj)
        context = _detail_context(request, request_obj, composer=form)
        response = render(request, "desk/request_detail.html", context, status=400)
        access.note(request, AccessKind.TICKET, ticket_id=request_obj.pk)
    patch_cache_control(response, private=True)  # like the page (request_detail)
    return response


@transaction.non_atomic_requests
@login_required
@require_POST
def handover_acknowledge(request, pk, entry_pk):
    try:
        saved = services.acknowledge_handover(
            actor=request.user,
            request_id=pk,
            entry_id=entry_pk,
            expected_revision=whole_number(request.POST.get("expected_revision")) or 0,
        )
    except ServiceRequest.DoesNotExist, ShiftHandover.DoesNotExist:
        raise Http404("No such ticket or handover.") from None
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(_record_url(ServiceRequest(pk=pk), _back(request)))
    messages.success(request, "Handover acknowledged.")
    return _after_change(request, saved, anchor=f"#handover-{entry_pk}")


@login_required
@require_POST
def request_take(request, pk):
    request_obj = _request_or_404(request.user, pk)
    try:
        saved = services.take(
            actor=request.user,
            request=request_obj,
            # A malformed value (a page from before revisions were sent as plain numbers) is no
            # revision: refused as stale, not an error.
            expected_revision=whole_number(request.POST.get("expected_revision", "")) or 0,
        )
    except ServiceRequest.DoesNotExist:
        raise Http404("No such ticket.") from None
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        if saved.assignee_id == request.user.pk:
            messages.success(request, "Assigned to you.")
        else:
            messages.info(request, "A ticket rule moved the ticket to another team, unassigned.")
        return _after_change(request, request_obj)
    return redirect(_record_url(request_obj, _back(request)))


def _action_form(
    request,
    request_obj,
    form,
    *,
    title,
    submit_label,
    apply,
    template=None,
    extra=None,
    reread=None,
    access_kind=None,
):
    """Render and handle one of the request page's action forms (the shared form dialog).
    `extra` adds to the template's context. `reread` reads the request again for a refused form
    (default: _request_or_404), so a page that draws more than the ticket (a complaint and its
    record) draws it all from that one new reading. `access_kind`, for a form that shows what the
    ticket records (a complaint's rationale and findings), notes the drawn page as read
    (core.access)."""
    record_url = _record_url(request_obj, _back(request))
    if request.method == "POST" and form.is_valid():
        try:
            message = apply(form.cleaned_data)
        except ServiceRequest.DoesNotExist:
            raise Http404("No such ticket.") from None  # left the actor's scope meanwhile
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, message)
            return _after_change(request, request_obj)
    if request.method == "POST":
        # Scope again before the refused form shows anything about the request.
        request_obj = reread() if reread else _request_or_404(request.user, request_obj.pk)
        # Decided on the reading the page is drawn from, once: completing the fields alone cannot
        # make a form drawn from an earlier reading saveable.
        if (
            form.is_bound
            and form.errors
            and _posted_earlier(request, request_obj)
            and STALE_TICKET not in form.non_field_errors()
        ):
            form.add_error(None, STALE_TICKET)
    response = render(
        request,
        template or "desk/request_action.html",
        {
            "page_title": f"{title}: {request_obj.number}",
            "req": request_obj,
            "form": form,
            "submit_label": submit_label,
            "cancel_url": record_url,
            "list_query": _back(request),
            "crumbs": [
                ("Tickets", _queue_url(_back(request))),
                (request_obj.number, record_url),
                (title, None),
            ],
            **(extra or {}),
        },
    )
    add_never_cache_headers(response)  # a refused form shows what was typed again
    if access_kind:
        access.note(request, access_kind, ticket_id=request_obj.pk)
    return response


def _revision(request, request_obj):
    return {"expected_revision": ticket_revision(request, request_obj)}


@login_required
def request_assign(request, pk):
    request_obj = _request_or_404(request.user, pk)
    placement = _placement(request_obj)
    form = AssignForm(
        request.POST or None,
        placement=placement,
        actor=request.user,
        ticket=request_obj,
        initial={
            **_revision(request, request_obj),
            "assign_to": f"{request_obj.team_id}:{request_obj.assignee_id or ''}",
        },
    )

    def apply(data):
        team, assignee = data["assign_to"]
        services.assign(
            actor=request.user,
            request=request_obj,
            expected_revision=data["expected_revision"],
            team=team,
            assignee=assignee,
            reason=data["reason"],
        )
        if (
            assignee is not None
            and request_obj.is_complaint
            and ComplaintReview.objects.filter(
                request=request_obj, request__in=staff_requests(request.user), reviewed_by=assignee
            ).exists()
        ):
            messages.warning(
                request,
                f"{person_name(assignee)} reviewed this complaint and was assigned to it, so "
                "that review no longer counts. Another supervisor must review it before it "
                "can close.",
            )
        return "Assignment changed."

    return _action_form(
        request,
        request_obj,
        form,
        title="Assign",
        submit_label="Assign",
        apply=apply,
        template="desk/request_assign.html",
        extra={"placement": placement},
    )


@login_required
def request_status(request, pk):
    request_obj = _request_or_404(request.user, pk)
    if request_obj.status == Status.CLOSED:
        raise PermissionDenied("A closed ticket cannot change.")
    form = StatusForm(
        request.POST or None, current=request_obj.status, initial=_revision(request, request_obj)
    )

    def apply(data):
        services.change_status(
            actor=request.user,
            request=request_obj,
            expected_revision=data["expected_revision"],
            status=data["status"],
            summary=data["summary"],
            reason=data["reason"],
        )
        return "Status changed."

    return _action_form(
        request, request_obj, form, title="Change status", submit_label="Change status", apply=apply
    )


@login_required
def request_country(request, pk):
    ticket = _request_or_404(request.user, pk)
    if not locations_enabled():
        raise Http404("Country corrections are not enabled.")
    if ticket.status == Status.CLOSED:
        raise PermissionDenied("A closed ticket cannot change.")
    form = CountryCorrectionForm(
        request.POST or None, initial={**_revision(request, ticket), "country": ticket.country}
    )

    def apply(data):
        services.correct_country(actor=request.user, request=ticket, **data)
        return "Country corrected."

    return _action_form(
        request, ticket, form, title="Correct country", submit_label="Correct country", apply=apply
    )


@login_required
def request_properties(request, pk):
    request_obj = _request_or_404(request.user, pk)
    form = PropertiesForm(
        request.POST or None,
        category=request_obj.category,
        initial={
            **_revision(request, request_obj),
            "category": request_obj.category_id,
            "priority": request_obj.priority,
            "original_problem_reason": applied_version(request_obj.problem_reason),
        },
    )

    def apply(data):
        services.update_properties(
            actor=request.user,
            request=request_obj,
            expected_revision=data["expected_revision"],
            priority=data["priority"],
            category=data["category"],
            reason=data["reason"],
            original_problem_reason=data["original_problem_reason"],
        )
        return "Details changed."

    return _action_form(
        request,
        request_obj,
        form,
        title="Edit category and priority",
        submit_label="Save changes",
        apply=apply,
        template="desk/request_properties.html",
    )


@login_required
def request_complaint_mark(request, pk):
    request_obj = _request_or_404(request.user, pk)
    marking = not request_obj.is_complaint
    if not marking and not is_supervisor(request.user):
        raise PermissionDenied("Only a supervisor can unmark a complaint.")
    form = ReasonForm(request.POST or None, initial=_revision(request, request_obj))

    def apply(data):
        services.set_complaint(
            actor=request.user,
            request=request_obj,
            expected_revision=data["expected_revision"],
            is_complaint=marking,
            reason=data["reason"],
        )
        return "Marked as a complaint." if marking else "No longer a complaint."

    title = "Mark as a complaint" if marking else "Unmark complaint"
    return _action_form(request, request_obj, form, title=title, submit_label=title, apply=apply)


def _complaint_or_404(request, pk):
    """The complaint, its record and the number of the nonconformance opened from it, read in one
    statement: the revision a complaint form posts and everything it draws come from the same
    moment (opening a nonconformance advances the ticket's revision)."""
    from nonconformance.models import Nonconformance

    try:
        request_obj = (
            staff_requests(request.user)
            .select_related(
                "client",
                "site",
                "contact",
                "category__parent",
                "team",
                "assignee",
                "created_by",
                "complaint_review",
            )
            .annotate(
                opened_number=Subquery(
                    Nonconformance.objects.filter(source_request=OuterRef("pk")).values("number")[
                        :1
                    ]
                )
            )
            .get(pk=pk)
        )
    except ServiceRequest.DoesNotExist:
        raise Http404("No such ticket.") from None
    # A form drawn while it was a complaint is answered by the service (stale), its draft kept.
    if not request_obj.is_complaint and not _posted_earlier(request, request_obj):
        raise Http404("This ticket is not a complaint.")
    return request_obj, getattr(request_obj, "complaint_review", None)


STALE_TICKET = "This ticket changed. Reload it and review the latest entries."


def _still_staff(user):
    try:
        services.current_staff(user)
    except PermissionDenied:
        return False
    return True


def _posted_earlier(request, request_obj):
    """Whether a POST carries a revision of an earlier reading of the ticket (a whole number below
    the current one). Such a form is answered by the service as stale, with its input kept, even
    if this reading no longer lets the poster make the change; anything else is decided here."""
    if request.method != "POST":
        return False
    posted = whole_number(request.POST.get("expected_revision"))
    return posted is not None and 1 <= posted < request_obj.revision  # revisions start at 1


@login_required
def complaint_decision(request, pk):
    request_obj, review = _complaint_or_404(request, pk)
    initial = _revision(request, request_obj)
    if review:
        initial.update(decision=review.decision, rationale=review.rationale)
    form = ComplaintDecisionForm(request.POST or None, initial=initial)

    def apply(data):
        services.decide_complaint(
            actor=request.user,
            request=request_obj,
            expected_revision=data["expected_revision"],
            decision=data["decision"],
            rationale=data["rationale"],
        )
        return "Decision recorded."

    return _guarded(
        request,
        request_obj,
        form,
        title="Investigation decision",
        access_kind=AccessKind.COMPLAINT,
        reread=lambda: _complaint_or_404(request, pk)[0],
        submit_label="Record decision",
        apply=apply,
    )


@login_required
def complaint_record(request, pk):
    request_obj, review = _complaint_or_404(request, pk)
    initial = _revision(request, request_obj)
    if review:
        initial.update(
            findings=review.findings,
            corrective_action_reference=review.corrective_action_reference,
            outcome_communicated_on=review.outcome_communicated_on,
            outcome_communicated_how=review.outcome_communicated_how,
        )
    form = ComplaintRecordForm(request.POST or None, initial=initial)
    posted_reference = request.method == "POST" and "corrective_action_reference" in request.POST
    if request_obj.opened_number and not posted_reference:
        # The nonconformance opened from the complaint takes the place of a free-text reference
        # (a stored one stays as it is). A form drawn before it was opened still posts the field:
        # it stays, so the service refuses the save (stale, or a changed reference) with the
        # typed reference kept, rather than saving the rest without it.
        del form.fields["corrective_action_reference"]

    def apply(data):
        values = dict(data)
        expected = values.pop("expected_revision")
        services.update_complaint(
            actor=request.user, request=request_obj, expected_revision=expected, **values
        )
        return "Complaint record saved."

    return _guarded(
        request,
        request_obj,
        form,
        title="Findings and outcome",
        access_kind=AccessKind.COMPLAINT,
        reread=lambda: _complaint_or_404(request, pk)[0],
        submit_label="Save record",
        apply=apply,
    )


@login_required
def complaint_review(request, pk):
    request_obj, review = _complaint_or_404(request, pk)
    if (refusal := services.review_refusal(request.user, request_obj, review)) and not (
        _posted_earlier(request, request_obj)
    ):
        raise PermissionDenied(refusal)
    form = ComplaintReviewForm(request.POST or None, initial=_revision(request, request_obj))

    def apply(data):
        services.review_complaint(
            actor=request.user,
            request=request_obj,
            expected_revision=data["expected_revision"],
            note=data["note"],
        )
        return "Complaint reviewed. The ticket can now be closed."

    return _action_form(
        request,
        request_obj,
        form,
        title="Review complaint",
        access_kind=AccessKind.COMPLAINT,
        submit_label="Approve review",
        apply=apply,
        template="desk/complaint_review.html",
        reread=lambda: _complaint_or_404(request, pk)[0],
    )


def _guarded(request, request_obj, form, **kwargs):
    """An action form that services refuse with PermissionDenied: shown as a page error."""
    apply = kwargs.pop("apply")

    def checked(data):
        try:
            return apply(data)
        except PermissionDenied as exc:
            if not _still_staff(request.user):
                raise  # no longer staff: 403, nothing of the ticket drawn again
            raise ValidationError(str(exc)) from exc

    if not (
        is_supervisor(request.user)
        or request.user.pk == request_obj.assignee_id
        or _posted_earlier(request, request_obj)
    ):
        raise PermissionDenied("The assignee or a supervisor records the complaint.")
    return _action_form(request, request_obj, form, apply=checked, **kwargs)


@login_required
def entry_withdraw(request, pk, entry_pk):
    request_obj = _request_or_404(request.user, pk)
    if not is_supervisor(request.user):
        raise PermissionDenied("Only a supervisor can withdraw a reply.")
    entry = get_object_or_404(RequestEntry, pk=entry_pk, request=request_obj, kind=EntryKind.REPLY)
    form = WithdrawForm(request.POST or None, initial=_revision(request, request_obj))

    def apply(data):
        services.withdraw_reply(
            actor=request.user,
            entry=entry,
            reason=data["reason"],
            expected_revision=data["expected_revision"],
        )
        return "Reply withdrawn from client view."

    if entry.withdrawn_at is not None:
        return redirect(_record_url(request_obj, _back(request)))
    return _action_form(
        request,
        request_obj,
        form,
        title="Withdraw reply",
        submit_label="Withdraw from client view",
        apply=apply,
        template="desk/entry_withdraw.html",
    )


@transaction.non_atomic_requests
@login_required
def request_history(request, pk):
    with one_reading():
        request_obj = _request_or_404(reading_account(request), pk)
        if not is_supervisor(request.user):
            raise PermissionDenied("A ticket's audit history is for supervisors.")
        return _history_page(request, request_obj)


def _history_page(request, request_obj):
    """The audit trail of a request, its entries, its complaint record and its links."""
    continuing, duplicates = duplicate_links(request_obj, staff_requests(request.user))
    response = render(
        request,
        "desk/request_history.html",
        {
            "page_title": f"History of {request_obj.number}",
            "req": request_obj,
            "events": ticket_history(request_obj, continuing, duplicates, request=request),
            "record_url": _record_url(request_obj, _back(request)),
            "list_url": _queue_url(_back(request)),
            "access_url": _ticket_page_url("desk:request-access", request_obj, _back(request)),
        },
    )
    access.note(request, AccessKind.HISTORY, ticket_id=request_obj.pk)
    return response


def _ticket_page_url(name, request_obj, list_query=""):
    """A ticket's own page `name` (its audit history, who opened it), carrying the queue."""
    url = reverse(name, args=[request_obj.pk])
    return f"{url}?{urlencode({'list': list_query})}" if list_query else url


@transaction.non_atomic_requests  # one_reading opens its own transaction (ATOMIC_REQUESTS)
@login_required
@require_GET
def request_access(request, pk):
    """Who opened the ticket (supervisors): its access records, newest first (core.access,
    desk.opened). The access check, the role and the records come from one reading; opening this
    page is recorded too."""
    with one_reading():
        account = reading_account(request)
        request_obj = _request_or_404(account, pk)
        if not is_supervisor(account):
            raise PermissionDenied("Who opened a ticket is for supervisors.")
        list_query = _back(request)
        # Every page of one reading is drawn as of the first: the pager's links carry `upto`, never
        # beyond the newest record now (0: as of before the first record).
        newest = opened.newest(request_obj)
        upto = whole_number(request.GET.get("upto"))
        upto = newest if upto is None else min(upto, newest)
        query = request.GET.copy()
        query["upto"] = str(upto)
        request.GET = query
        response = render(
            request,
            "desk/request_access.html",
            {
                "page_title": f"Who opened {request_obj.number}",
                "req": request_obj,
                "page_obj": opened.page(request_obj, request.GET.get("page"), upto),
                "record_url": _record_url(request_obj, list_query),
                "history_url": _ticket_page_url("desk:request-history", request_obj, list_query),
                "list_url": _queue_url(list_query),
            },
        )
        access.note(request, AccessKind.ACCESS, ticket_id=request_obj.pk)
    return response


# ------------------------------------------------------------------------------ saved views


def _filter_summary(params, user):
    """The filters a new view will store, as (label, value) pairs for the form page."""
    try:
        stored = saved_views.clean_filters(params, user)
    except ValidationError:
        return []
    form = RequestFilter(stored, user=user)
    form.is_valid()
    pairs = []
    for name, value in stored.items():
        field = form.fields[name]
        shown = form.cleaned_data.get(name, value)
        if hasattr(field, "choices") and not hasattr(field, "queryset"):
            shown = dict(field.choices).get(value, value)
        label = "View" if name == "view" else form[name].label
        pairs.append((label, shown))
    return pairs


@login_required
def view_create(request):
    require_staff(request.user)
    list_query = (
        request.GET.get("list", "") if request.method == "GET" else request.POST.get("list", "")
    )
    params = _queue_in_order(list_query)  # the view keeps the order the queue showed
    if params is None:
        return HttpResponseBadRequest("The list's address has too many parameters to save.")
    form = SavedViewForm(request.POST or None)
    if not is_supervisor(request.user):
        form.fields["shared_with"].choices = [("private", "Only me")]
    list_url = _queue_url(list_query)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            view = saved_views.create_view(
                actor=request.user,
                name=data["name"],
                shared_with=data["shared_with"],
                team=data["team"],
                params=params,
                sort=params.get("sort", ""),
            )
        except (ValidationError, PermissionDenied) as exc:
            if isinstance(exc, PermissionDenied):
                exc = ValidationError(str(exc))
            _errors(form, exc)
        else:
            messages.success(request, f"View “{view.name}” saved.")
            return redirect(_saved_url(view))
    return render(
        request,
        "desk/view_form.html",
        {
            "page_title": "Save view",
            "form": form,
            "list_query": list_query,
            "filters": _filter_summary(params, request.user),
            "cancel_url": list_url,
            "submit_label": "Save view",
            "crumbs": [("Tickets", list_url), ("Save view", None)],
        },
    )


@login_required
def view_edit(request, pk):
    require_staff(request.user)
    view = get_object_or_404(SavedView, pk=pk, owner=request.user)
    if request.method == "GET" and request.GET.get("confirm") == "delete":
        return render(
            request,
            "desk/view_delete.html",
            {
                "page_title": f"Delete view {view.name}?",
                "view": view,
                "cancel_url": _saved_url(view),
            },
        )
    form = SavedViewForm(
        request.POST or None,
        initial={"name": view.name, "shared_with": view.shared_with, "team": view.team_id},
    )
    if not is_supervisor(request.user) and view.shared_with == "private":
        form.fields["shared_with"].choices = [("private", "Only me")]
    # The view's revision the page belongs to: read now when drawn; on a POST the one the page
    # sent, kept when it is drawn again, so a refused page is not made current by drawing it.
    drawn = (
        whole_number(request.POST.get("expected_revision", "")) or 0
        if request.method == "POST"
        else view.revision
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            saved_views.update_view(
                actor=request.user,
                view=view,
                expected_revision=drawn,
                name=data["name"],
                shared_with=data["shared_with"],
                team=data["team"],
            )
        except (ValidationError, PermissionDenied) as exc:
            if isinstance(exc, PermissionDenied):
                exc = ValidationError(str(exc))
            _errors(form, exc)
        else:
            messages.success(request, "View saved.")
            return redirect(_saved_url(view))
    return render(
        request,
        "desk/view_form.html",
        {
            "page_title": f"Edit view {view.name}",
            "form": form,
            "view": view,
            "drawn_revision": drawn,
            "cancel_url": _saved_url(view),
            "submit_label": "Save changes",
            "crumbs": [("Tickets", reverse("desk:request-list")), (view.name, None)],
        },
    )


@login_required
@require_POST
def view_delete(request, pk):
    require_staff(request.user)
    view = get_object_or_404(SavedView, pk=pk, owner=request.user)
    try:
        saved_views.delete_view(
            actor=request.user,
            view=view,
            expected_revision=request.POST.get("expected_revision", ""),
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("desk:view-edit", pk=pk)
    messages.success(request, f"View “{view.name}” deleted.")
    return redirect("desk:request-list")


@login_required
@require_POST
def view_move(request, pk):
    require_staff(request.user)
    view = get_object_or_404(SavedView, pk=pk, owner=request.user)
    saved_views.move_view(actor=request.user, view=view, direction=request.POST.get("direction"))
    return redirect(_safe_next(request, _saved_url(view)))
