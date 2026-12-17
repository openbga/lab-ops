"""The client portal's request pages (requirements P1 to P4): the request list, raising a request
(and a follow-up to a closed one), the request page with its client-visible conversation, and the
reply. Every read starts from desk.portal_scope.portal_requests; a request outside it is a 404,
a staff account is refused (403, clients.portal.client_required).

The conversation comes only from desk.visibility.client_visible plus status-change events;
links only where staff chose to show them and never person-level ones. Internal notes, logged
contacts, other events, team members, assignee, priority, service clocks and complaint records
never reach these templates.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from approvals.selectors import with_approval_state
from attachments.selectors import with_files
from attachments.services import add_entry_with_files, create_request_with_files
from clients.portal import client_required
from core import access
from core.concurrency import one_reading, reading_account
from core.lists import list_response, return_list_params
from core.models import AccessKind
from locations.models import locations_enabled
from pickups.outcomes import has_pickup, portal_pickup
from taxonomy import terms
from taxonomy.choices import Priority

from . import ratings
from .duplicate_links import duplicate_links
from .models import AuthorCapacity, EntryKind, ServiceRequest, Status
from .portal_dashboard import ordered_for_queue, ticket_list_query
from .portal_forms import (
    REPLYABLE,
    PortalRequestFilter,
    RaiseRequestForm,
    ReplyForm,
    UnsentReplyForm,
    client_status,
)
from .portal_scope import portal_requests, raised_by
from .services import STALE
from .visibility import client_visible, with_assistant_names

SIGNATURE_LIMIT = 3  # follow-up chain shown on the page


PORTAL_COLUMNS = {
    "number": "pk",
    "subject": "subject",
    "status": "queue",  # waiting for you, other open, resolved, closed; newest update first
    "updated": "updated_at",
    "created": "created_at",
}


@never_cache
@transaction.non_atomic_requests
@client_required
def request_list(request):
    with one_reading():
        reader = reading_account(request)
        if reader.client_id is None or not reader.is_active:
            raise PermissionDenied("The client portal is for client accounts.")
        query = ticket_list_query(reader)
        query["queryset"] = ordered_for_queue(
            with_approval_state(query["queryset"]).select_related("category", "site")
        ).annotate(has_new_reply=F("unread"))
        return list_response(
            request,
            **query,
            columns=PORTAL_COLUMNS,
            default_sort="status",
            template="desk/portal/request_list.html",
            title="Tickets",
            placeholder="Number, subject or your reference",
            inline=("status", "replies"),
        )


def _shown_links(service_request):
    """Links staff chose to show the client, never person-level ones. Empty until the links
    app provides them."""
    try:
        from links.models import LinkAttachment
    except ImportError:  # pragma: no cover - the links app is part of the contract
        return []
    fields = {f.name for f in LinkAttachment._meta.get_fields()}
    if not {"shown_to_client", "is_person", "removed_at", "request"} <= fields:
        return []
    return list(
        LinkAttachment.objects.filter(
            request=service_request,
            shown_to_client=True,
            is_person=False,
            removed_at__isnull=True,
            link__is_person=False,
        )
        .select_related("link", "link__system")
        .order_by("added_at", "pk")
    )


def _conversation(service_request):
    """Client-visible replies and status changes, oldest first. Nothing else. A reply's files
    are listed with it, never a withdrawn one (attachments)."""
    replies = client_visible(service_request.entries.all())
    statuses = service_request.entries.filter(kind=EntryKind.EVENT, event_action="status_changed")
    entries = with_files(
        with_assistant_names(replies | statuses)
        .select_related("author", "author__client")
        .order_by("created_at", "pk")
    )
    items = []
    for entry in entries:
        if entry.kind == EntryKind.EVENT:
            new = (entry.event_data or {}).get("new")
            if new not in Status.values:
                continue
            items.append({"kind": "status", "at": entry.created_at, "status": client_status(new)})
        else:
            items.append(
                {
                    "kind": "reply",
                    "at": entry.created_at,
                    "body": entry.body,
                    # Recorded when the entry was written; never re-derived from the account.
                    "from_client": entry.author_capacity == AuthorCapacity.CLIENT,
                    "author": entry.author,
                    "attribution": (
                        f"Via assistant {entry.assistant_name}" if entry.assistant_name else ""
                    ),
                    "files": [f for f in entry.attachments.all() if f.withdrawn_at is None],
                }
            )
    return items


def _signature(service_request):
    """How staff replies are signed in the portal: the team and the laboratory, never a person."""
    from core.models import Lab

    lab = Lab.objects.filter(pk=1).values_list("name", flat=True).first() or "The laboratory"
    return f"{service_request.team.name}, {lab}"


def _portal_request(user, number):
    return get_object_or_404(
        with_approval_state(portal_requests(user))
        .annotate(has_pickup=has_pickup())
        .select_related("category", "site", "team", "laboratory", "follow_up_of", "filled_form"),
        number=number,
    )


@never_cache  # form details may hold the client's patient information (request_forms)
@transaction.non_atomic_requests  # one_reading opens its own transaction (ATOMIC_REQUESTS)
@client_required
def request_detail(request, number, reply_form=None):
    # One reading for the access check and the whole page, drawing included: the reply form
    # carries the revision of the conversation, status and details shown, so a reply the
    # laboratory adds while the page is drawn is either shown with its revision or not at all.
    with one_reading():
        reader = reading_account(request)
        if reader.client_id is None or not reader.is_active:
            raise PermissionDenied("The client portal is for client accounts.")
        return _request_page(request, number, reply_form)


def _request_page(request, number, reply_form):
    from approvals.runtime_models import State
    from approvals.work import portal_review

    from .fulfilment import portal_order

    service_request = _portal_request(request.user, number)
    # Also drawn by a refused reply: the help is this page's (core.page_docs).
    request.documentation_page = ("portal:request-detail", {"number": number})
    ordinary = portal_requests(request.user)
    continuing, duplicates = duplicate_links(service_request, ordinary)
    follow_up_of = service_request.follow_up_of
    if follow_up_of is not None and not ordinary.filter(pk=follow_up_of.pk).exists():
        follow_up_of = None  # never name a request the account cannot see
    list_params = return_list_params(request, PortalRequestFilter)
    can_reply = service_request.status in REPLYABLE
    unsent_reply = None
    if reply_form is not None and not can_reply:
        # A reply refused because the ticket is closed now, read after the refusal: the notice
        # says so and the text comes back, read only, instead of a reply form the ticket no
        # longer takes (a reply of files only gets the notice).
        body = reply_form.data.get("body", "")
        unsent_reply = UnsentReplyForm(initial={"body": body})
        unsent_reply.has_text = bool(body.strip())
        reply_form = None
    if reply_form is None and can_reply:
        reply_form = ReplyForm(initial={"expected_revision": service_request.revision})
    resolution_id = ratings.pending_resolution(actor=request.user, ticket=service_request)
    response = render(
        request,
        "desk/portal/request_detail.html",
        {
            "page_title": f"{service_request.number} {service_request.subject}",
            "service_request": service_request,
            "pickup": portal_pickup(actor=request.user, ticket=service_request),
            "fulfilment": portal_order(actor=request.user, request=service_request),
            "client_review": portal_review(request.user, service_request)
            if service_request.approval_state == State.WAITING
            else None,
            "locations": locations_enabled(),
            "status": client_status(service_request.status),
            "conversation": _conversation(service_request),
            "links": _shown_links(service_request),
            "follow_up_of": follow_up_of,
            "continuing": continuing,
            "duplicates": duplicates.values(),
            "follow_ups": ordinary.filter(follow_up_of=service_request).order_by("pk")[
                :SIGNATURE_LIMIT
            ],
            "signature": _signature(service_request),
            "rating_url": reverse(
                "portal:request-rate",
                args=[number, resolution_id],
                query={"list": urlencode(list_params)} if list_params else None,
            )
            if resolution_id
            else None,
            "rating_choices": ratings.Rating.choices,
            "can_reply": can_reply,
            "reply_form": reply_form,
            "unsent_reply": unsent_reply,
            "list_url": reverse("portal:request-list", query=list_params),
            "reply_url": reverse(
                "portal:request-reply",
                args=[number],
                query={"list": urlencode(list_params)} if list_params else None,
            ),
            "is_closed": service_request.status == Status.CLOSED,
        },
    )
    # Drawn: the ticket is recorded as opened (its form details note each patient-marked answer
    # they show, request_forms.templatetags). A refused reply drawn again is opened again.
    access.note(request, AccessKind.TICKET, ticket_id=service_request.pk)
    return response


@transaction.non_atomic_requests
@never_cache
@client_required
@require_POST
def request_rate(request, number, resolution_id):
    ticket = get_object_or_404(
        portal_requests(request.user).filter(raised_by(request.user)), number=number
    )
    values = request.POST.getlist("rating")
    try:
        decision = ratings.decide(
            actor=request.user,
            ticket=ticket,
            resolution_id=resolution_id,
            choice=values[0] if len(values) == 1 else None,
        )
    except ServiceRequest.DoesNotExist:
        raise Http404("No such ticket.") from None
    except ValidationError as exc:
        result, failed = exc.messages[0], True
    else:
        result = "Service rating saved." if decision.rating else "Question skipped."
        failed = False
    if request.headers.get("HX-Request"):
        return render(
            request,
            "desk/portal/_rating.html",
            {"result": result, "failed": failed},
            status=422 if failed else 200,
        )
    messages.add_message(request, messages.ERROR if failed else messages.SUCCESS, result)
    list_params = return_list_params(request, PortalRequestFilter)
    return redirect(
        reverse(
            "portal:request-detail",
            args=[number],
            query={"list": urlencode(list_params)} if list_params else None,
        )
    )


@transaction.non_atomic_requests  # the service opens its own; the redraw its own reading
@client_required
@require_http_methods(["GET", "HEAD", "POST"])
def request_reply(request, number):
    list_params = return_list_params(request, PortalRequestFilter)
    detail_url = reverse(
        "portal:request-detail",
        args=[number],
        query={"list": urlencode(list_params)} if list_params else None,
    )
    if request.method != "POST":
        # A refused reply is drawn at this address; signing in again from it (the sign-in page
        # returns to the address on screen) opens the ticket, which checks its own access, with
        # the list it was opened from.
        return redirect(detail_url)
    service_request = _portal_request(request.user, number)
    form = ReplyForm(request.POST, request.FILES)
    if service_request.status not in REPLYABLE:
        # Closed after the page was drawn: the page again, with the text typed (never sent).
        return request_detail(request, number, reply_form=form)
    if form.is_valid():
        try:
            add_entry_with_files(
                files=form.cleaned_data["files"],
                actor=request.user,
                request=service_request,
                kind=EntryKind.REPLY,
                body=form.cleaned_data["body"],
                expected_revision=form.cleaned_data["expected_revision"],
            )
        except ServiceRequest.DoesNotExist:
            raise Http404("No such ticket.") from None
        except ValidationError as exc:
            if STALE in exc.messages:
                # The shared message says to reload, which here would send the form again.
                form.add_error(None, STALE_REPLY)
            else:
                _form_errors(form, exc)
        else:
            messages.success(request, "Reply sent to the laboratory.")
            return redirect(f"{detail_url}#conversation")
    return request_detail(request, number, reply_form=form)


STALE_REPLY = (
    "This ticket changed after you opened it, so your reply was not sent. Copy your text, open "
    "the ticket again from Tickets and read the conversation. If your reply is already there, it "
    "was sent: do not send it again. Otherwise paste it and send it."
)


def _form_errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


@client_required
def request_create(request):
    follow_up_of = None
    follow_up_number = request.GET.get("follow_up") or request.POST.get("follow_up") or ""
    if follow_up_number:
        follow_up_of = _portal_request(request.user, follow_up_number)
        if follow_up_of.status != Status.CLOSED:
            raise Http404("Only a closed ticket takes a follow-up.")
    form = RaiseRequestForm(
        request.POST or None,
        request.FILES or None,
        user=request.user,
        initial={"follow_up": follow_up_of.number if follow_up_of else ""},
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            created = create_request_with_files(
                files=data["files"],
                actor=request.user,
                category=data["category"],
                subject=data["subject"],
                first_entry_kind=EntryKind.REPLY,
                first_entry_body=data["description"],
                channel="portal",
                site=data.get("site"),
                country=data.get("country", ""),
                client_reference=data["client_reference"],
                priority=Priority.HIGH if data["urgent"] else None,
                follow_up_of=follow_up_of,
                # The topics' settings when the page was drawn.
                drawn_terms=request.POST.get(terms.FIELD, ""),
            )
        except PermissionDenied:
            raise
        except ValidationError as exc:
            _form_errors(form, exc)
        else:
            messages.success(
                request, f"Ticket {created.number} sent. It is now with the laboratory."
            )
            return redirect("portal:request-detail", number=created.number)
    # Drawn in one reading, so that typing given back into the form (accounts.kept) is taken only
    # if the page draws: a page that fails leaves it to the next one.
    with one_reading():
        return render(
            request,
            "desk/portal/request_form.html",
            {
                "page_title": "New follow-up ticket" if follow_up_of else "New ticket",
                "form": form,
                "follow_up_of": follow_up_of,
                "category_terms": terms.drawn(form.fields["category"].queryset),
            },
        )
