"""Portal decisions and the staff dialogs for requesting or recording client approval."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from clients.approvers import can_approve
from clients.portal import client_required
from core import access
from core.concurrency import one_reading, reading_account
from core.models import AccessKind
from desk.models import ServiceRequest
from desk.portal_scope import portal_requests
from desk.selectors import staff_requests

from . import client_workflow, eligibility, work
from .client_forms import ChangeRequestForm, ClientDecisionForm, ExternalDecisionForm
from .runtime_models import Attempt, State
from .work_views import approval_revision, staff_reader

ACTIONS = {
    "decide": (
        ClientDecisionForm,
        "Review client approval",
        client_workflow.decide,
        "Decision sent to the laboratory.",
    ),
    "record-external": (
        ExternalDecisionForm,
        "Record client decision",
        client_workflow.record_external,
        "Client decision recorded.",
    ),
    "request-change": (
        ChangeRequestForm,
        "Request client approval",
        client_workflow.request_change,
        "Client approval requested.",
    ),
}


def _target(request, pk, action):
    """Authorize the ticket and exact ask in the same reading as its summary."""
    portal = action == "decide"
    if portal:
        user = reading_account(request)
        if user.client_id is None or not user.is_active:
            raise PermissionDenied
        tickets = portal_requests(user)
    else:
        user = staff_reader(request)
        tickets = staff_requests(user)
    if action == "request-change":
        ticket = get_object_or_404(tickets, pk=pk)
        if not eligibility.can_request_change(user, ticket):
            raise Http404
        return ticket, None

    attempt = get_object_or_404(
        Attempt.objects.select_related("ticket", "slot"),
        pk=pk,
        ticket__in=tickets,
        ticket__status__in=eligibility.WORKABLE,
        current__state=State.WAITING,
        slot__client_approval=True,
    )
    allowed = (
        can_approve(user, attempt.ticket)
        if portal
        else eligibility.can_record_external(user, attempt)
    )
    if not allowed:
        raise Http404
    review = work.client_review(attempt)
    if review is None:
        raise Http404
    return attempt.ticket, review


def _detail(ticket, portal):
    if portal:
        return reverse("portal:request-detail", args=[ticket.number])
    return reverse("desk:request-detail", args=[ticket.pk])


def _draw(request, action, ticket, review, form):
    portal = action == "decide"
    title = ACTIONS[action][1]
    detail = _detail(ticket, portal)
    response = render(
        request,
        "approvals/client/action.html",
        {
            "layout": "layouts/portal.html" if portal else "base.html",
            "page_title": title,
            "submit_label": "Send decision" if portal else title,
            "number": ticket.number,
            "review": review,
            "action": action,
            "stale": approval_revision(request, ticket) != ticket.revision,
            "form": form,
            "cancel_url": detail,
            "crumbs": [
                ("Tickets", reverse("portal:request-list" if portal else "desk:request-list")),
                (ticket.number, detail),
                (title, None),
            ],
        },
    )
    if review:
        access.note(request, AccessKind.TICKET, ticket_id=ticket.pk)
    return response


def _action(request, pk, action):
    form_class, _, apply, success = ACTIONS[action]
    with one_reading():
        ticket, review = _target(request, pk, action)
        seen = approval_revision(request, ticket)
        form = form_class(
            request.POST if request.method == "POST" else None, initial={"expected_revision": seen}
        )
        if not form.is_valid() or seen != ticket.revision:
            return _draw(request, action, ticket, review, form)

    try:
        target = {"attempt_id": review.attempt_id} if review else {}
        apply(actor=request.user, ticket=ticket, **target, **form.cleaned_data)
    except ServiceRequest.DoesNotExist as exc:
        raise Http404 from exc
    except ValidationError as exc:
        with one_reading():
            ticket, review = _target(request, pk, action)
            if action == "decide":
                # Failures in downstream staff rules must not reveal their details.
                form.add_error(None, "Decision not sent. Review the ticket and try again.")
            elif hasattr(exc, "message_dict"):
                for name, errors in exc.message_dict.items():
                    form.add_error(name if name in form.fields else None, errors)
            else:
                form.add_error(None, exc)
            return _draw(request, action, ticket, review, form)
    messages.success(request, success)
    return redirect(_detail(ticket, action == "decide"))


@transaction.non_atomic_requests
@never_cache
@client_required
@require_http_methods(["GET", "HEAD", "POST"])
def decide(request, pk):
    return _action(request, pk, "decide")


@transaction.non_atomic_requests
@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def staff_action(request, pk, action):
    return _action(request, pk, action)
