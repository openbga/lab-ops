"""Approval lists and staff actions. Only the ticket itself shows answer history."""

from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.roles import require_staff
from core import access
from core import signing as signature_checks
from core.concurrency import after_reading, one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from core.models import AccessKind
from desk.forms import ReasonForm, ticket_revision
from desk.models import ServiceRequest
from jobs.actor import is_system_account

from . import eligibility, signing, work, workflow
from .runtime_models import Attempt
from .selectors import work_tickets
from .work_forms import DecisionForm, SignedDecisionForm, WorkFilter


def staff_reader(request):
    user = reading_account(request)
    require_staff(user)
    if is_system_account(user):
        raise PermissionDenied
    return user


def todo_query(user, *, now, team=None, teams=None):
    """The list's filters and deadlines also determine its dashboard counts."""
    if teams is None:
        teams = work.overseen_teams(user)
    waiting = work.for_team(user, team) if team else work.todo(user)
    return {
        "queryset": waiting.select_related("ticket__team", "slot"),
        "form_class": partial(WorkFilter, teams=teams),
        "search_fields": ("ticket__subject", "ticket__number", "slot__name"),
        "filter_fields": {},
        "refine": lambda qs, data: work.overdue(qs, now) if data["overdue"] else qs,
    }


@login_required
@never_cache
def todo(request):
    with one_reading():
        user = staff_reader(request)
        now = timezone.now()
        teams = work.overseen_teams(user)
        inline = ("team", "overdue") if teams.exists() else ("overdue",)

        # An unknown or unauthorized team is an invalid filter, never a wider queue.
        team = request.GET.get("team")
        if team:
            if "team" not in inline:
                raise Http404
            team = get_object_or_404(teams, pk=whole_number(team))
        return list_response(
            request,
            **todo_query(user, now=now, team=team, teams=teams),
            columns={
                "ticket": "ticket__number",
                "step": "slot__name",
                "team": "ticket__team__name",
                "asked": "asked_at",
                "due": "due_at",
            },
            default_sort="due",
            template="approvals/work_list.html",
            title="To decide",
            inline=inline,
            placeholder=_("Ticket number, subject or step"),
            extra={"now": now, "team": team},
        )


ACTIONS = {
    "decide": (
        "Record approval decision",
        eligibility.can_decide,
        workflow.decide,
        "Decision recorded.",
    ),
    "withdraw": (
        "Withdraw request",
        eligibility.can_withdraw,
        workflow.withdraw,
        "Request withdrawn.",
    ),
    "ask-again": (
        "Ask again",
        eligibility.can_ask_again,
        workflow.ask_again,
        "Decision requested again.",
    ),
}


def _attempt(user, pk):
    return get_object_or_404(
        Attempt.objects.filter(ticket__in=work_tickets(user)).select_related(
            "ticket__category", "slot"
        ),
        pk=pk,
    )


def _detail(ticket):
    return reverse("desk:request-detail", args=[ticket.pk])


def approval_revision(request, ticket):
    # The ticket can change between reading the answers and opening a dialog.
    # Keep the revision in the link for full-page and no-script navigation too.
    seen = ticket_revision(request, ticket)
    if request.method != "POST" and "revision" in request.GET:
        if whole_number(request.GET["revision"]) != seen:
            return 0
    return seen


def _form(request, user, attempt, action, allowed):
    ticket = attempt.ticket
    seen = approval_revision(request, ticket)
    # A stale submission can return the person's own typing to a remaining
    # ticket reader, without offering a new signing preview or another save.
    stale = request.method == "POST" and seen and seen != ticket.revision
    if not stale and not allowed(user, attempt):
        raise Http404
    data = request.POST if request.method == "POST" else None
    initial = {"expected_revision": seen}
    if action != "decide":
        return ReasonForm(data, initial=initial)
    if attempt.slot.require_signature and seen == ticket.revision:
        form = SignedDecisionForm(
            data, initial=initial, request=request, preview=signing.preview(user, attempt)
        )
    else:
        form = DecisionForm(data, initial=initial)
    if not ticket.client_id or not eligibility.can_reply(user, attempt):
        form.fields.pop("reply", None)
    return form


def _draw(request, attempt, title, form, action):
    ticket = attempt.ticket
    detail = _detail(ticket)
    stale = approval_revision(request, ticket) != ticket.revision
    if isinstance(form, SignedDecisionForm):
        access.note(request, AccessKind.FORM_DETAILS, ticket_id=ticket.pk)
    return render(
        request,
        "approvals/work_action.html",
        {
            "page_title": title,
            "attempt": attempt,
            "action": action,
            "withdraw": action == "withdraw",
            "stale": stale,
            "form": form,
            "cancel_url": detail,
            "crumbs": [
                ("To decide", reverse("approvals:todo")),
                (ticket.number, detail),
                (title, None),
            ],
        },
    )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def action(request, pk, action):
    try:
        return _action(request, pk, action)
    except PermissionDenied, Http404:
        # The assignment or role may have gone away after the signing form
        # opened. Record the refusal without looking up an inaccessible ticket.
        if action == "decide" and request.method == "POST" and "history_boundary" in request.POST:
            signature_checks.refused(request, signing.KIND)
        raise


def _action(request, pk, action):
    title, allowed, apply, message = ACTIONS[action]
    with one_reading():
        user = staff_reader(request)
        attempt = _attempt(user, pk)
        ticket = attempt.ticket
        signed = action == "decide" and attempt.slot.require_signature
        if signed:
            title, apply, message = (
                "Sign approval decision",
                workflow.sign_decision,
                "Decision signed.",
            )
        form = _form(request, user, attempt, action, allowed)
        if not form.is_valid() or approval_revision(request, ticket) != ticket.revision:
            if signed and form.is_bound:
                after_reading(lambda: signature_checks.refused(request, signing.KIND))
            return _draw(request, attempt, title, form, action)

    # Check the factors outside the page's snapshot, in their own transaction.
    # Refusals and the account's failure counter survive a refused mutation.
    if signed and not form.check_signing():
        return _redraw(request, pk, title, action, form.errors.as_data())
    data = form.cleaned_data.copy()
    if signed:
        data.pop("signing_policy_revision")
        data.update(
            shown_digest=data.pop("history_boundary"),
            proof=form.proof,
            request_ref=getattr(request, "request_id", ""),
        )
    try:
        apply(actor=user, ticket=ticket, attempt_id=pk, **data)
    except ServiceRequest.DoesNotExist as exc:
        raise Http404 from exc
    except ValidationError as exc:
        errors = getattr(exc, "error_dict", None) or {None: exc}
        return _redraw(request, pk, title, action, errors)
    messages.success(request, message)
    if not work_tickets(user).filter(pk=ticket.pk).exists():
        return redirect("approvals:todo")
    return redirect(_detail(ticket))


def _redraw(request, pk, title, action, errors):
    """Recheck the assignment, answer visibility and signing policy after a refusal."""
    with one_reading():
        user = staff_reader(request)
        attempt = _attempt(user, pk)
        form = _form(request, user, attempt, action, ACTIONS[action][1])
        for name, error in errors.items():
            form.add_error(name if name in form.fields else None, error)
        return _draw(request, attempt, title, form, action)
