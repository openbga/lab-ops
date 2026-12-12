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
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from desk.forms import ReasonForm, ticket_revision
from desk.models import ServiceRequest
from jobs.actor import is_system_account

from . import eligibility, work, workflow
from .runtime_models import Attempt
from .selectors import work_tickets
from .work_forms import DecisionForm, WorkFilter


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
        "search_fields": ("ticket__number", "slot__name"),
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
            placeholder="Ticket number or step",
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


def _draw(request, attempt, title, form, action):
    ticket = attempt.ticket
    detail = _detail(ticket)
    stale = approval_revision(request, ticket) != ticket.revision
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
    title, allowed, apply, message = ACTIONS[action]
    with one_reading():
        user = staff_reader(request)
        attempt = _attempt(user, pk)
        ticket = attempt.ticket
        seen = approval_revision(request, ticket)
        # Preserve a refused submission when a second person already decided and
        # the first still has access to the ticket. It cannot be submitted again.
        stale = request.method == "POST" and seen != ticket.revision
        if not (stale and seen) and not allowed(user, attempt):
            raise Http404
        form_class = DecisionForm if action == "decide" else ReasonForm
        form = form_class(
            request.POST if request.method == "POST" else None, initial={"expected_revision": seen}
        )
        if not ticket.client_id or (
            action == "decide" and not eligibility.can_reply(user, attempt)
        ):
            form.fields.pop("reply", None)
        if not form.is_valid() or stale:
            return _draw(request, attempt, title, form, action)

    try:
        apply(actor=user, ticket=ticket, attempt_id=pk, **form.cleaned_data)
    except ServiceRequest.DoesNotExist as exc:
        raise Http404 from exc
    except ValidationError as exc:
        if hasattr(exc, "message_dict"):
            for name, errors in exc.message_dict.items():
                form.add_error(name if name in form.fields else None, errors)
        else:
            form.add_error(None, exc)
        with one_reading():
            attempt = _attempt(staff_reader(request), pk)
            return _draw(request, attempt, title, form, action)
    messages.success(request, message)
    if not work_tickets(user).filter(pk=ticket.pk).exists():
        return redirect("approvals:todo")
    return redirect(_detail(ticket))
