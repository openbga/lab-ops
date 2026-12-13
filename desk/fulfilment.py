"""Order quantities and whole-order status on client-visible item answers."""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.acting import acting_change
from approvals.models import State
from core.audit import record_event
from jobs.actor import is_system_account
from jobs.locks import share_lock
from request_forms.models import RequestTemplate

from . import services
from .fulfilment_lines import (
    Action,
    OrderLine,
    apply_quantities,
    balances,
    describe_changes,
    eligible_answers,
)
from .fulfilment_models import FulfilmentLine
from .models import FulfilmentChange, FulfilmentStatus, ServiceRequest, Status
from .permissions import is_supervisor

FILLING = (FulfilmentStatus.PARTLY_FILLED, FulfilmentStatus.FILLED)
QUANTITIES = (Action.SUPPLY, Action.CORRECT, Action.REVIEW)


@dataclass(frozen=True)
class PortalOrder:
    status: FulfilmentStatus
    lines: list[OrderLine]


@dataclass(frozen=True)
class StaffFulfilment(PortalOrder):
    needs_review: bool
    removed: list[OrderLine]
    can_fill: bool
    can_edit: bool
    token: str

    @property
    def legacy(self):
        return any(line.supplied is None for line in self.lines)

    @property
    def choices(self):
        supplied = any(line.supplied for line in self.lines)
        options = []
        if self.can_fill:
            if not self.legacy and any(line.remaining for line in self.lines):
                options.append(Action.SUPPLY)
            if supplied or self.legacy:
                options.append(Action.CORRECT)
            if not self.legacy and (
                self.needs_review or (supplied and self.status == FulfilmentStatus.CANCELLED)
            ):
                options.append(Action.REVIEW)
        if not supplied:
            options.extend([FulfilmentStatus.REQUESTED, FulfilmentStatus.IN_PROGRESS])
        options.append(FulfilmentStatus.CANCELLED)
        return tuple((option.value, option.label) for option in options if option != self.status)


def _answers(ticket):
    # Keep the status-only reader independent of answer decryption.
    return list(
        eligible_answers(ticket)
        .filter(superseded_at=None, value__isnull=False)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _latest(ticket, answers):
    latest = (
        ticket.fulfilment_changes.order_by("-ticket_revision")
        .annotate(quantified=Exists(FulfilmentLine.objects.filter(change_id=OuterRef("pk"))))
        .only("answer_ids", "status")
        .first()
    )
    if latest and latest.answer_ids == answers:
        return latest, FulfilmentStatus(latest.status), False
    return latest, FulfilmentStatus.REQUESTED, latest is not None


def _approval_evidence(ticket):
    """Use the pinned slots, including one-off steps. A missing current pointer
    or a decision on older item rows cannot authorize filling this order."""
    ends, skipped = [], []
    decisions = ticket.approval_slots.values_list(
        "current__state",
        "current__attempt_id",
        "current__attempt__end__outcome",
        "current__attempt__end__pk",
        "current__attempt__end__answer_ids",
    )
    if not decisions:
        return ends, skipped
    # Decisions also pin cleared answers. Dropping an entire list must not make
    # a decision covering only the untouched lists sufficient for the new order.
    answers = set(eligible_answers(ticket).filter(superseded_at=None).values_list("pk", flat=True))
    for state, attempt, outcome, end, approved in decisions:
        if state == State.SKIPPED:
            skipped.append(attempt)
        elif (
            state in (State.APPROVED, State.CHANGES)
            and outcome == state
            and answers.issubset(approved)
        ):
            ends.append(end)
        else:
            return None
    return ends, skipped


def _token(ticket, answers, removed):
    # Setup can change which current or removed items are shown without a ticket edit.
    earlier = sorted((line.answer_id, line.item_id) for line in removed)
    return salted_hmac(
        "desk.fulfilment", f"{ticket.pk}/{ticket.revision}/{answers}/{earlier}", algorithm="sha256"
    ).hexdigest()


def _known_without_form(ticket):
    return (
        ServiceRequest.filled_form.is_cached(ticket)
        and getattr(ticket, "filled_form", None) is None
    )


def _staff_order(ticket, answers, evidence):
    latest, status, review = _latest(ticket, answers)
    lines, removed = balances(ticket, answers, latest, review)
    return StaffFulfilment(
        status=status,
        lines=lines,
        needs_review=review,
        removed=removed,
        can_fill=evidence is not None,
        can_edit=ticket.status != Status.CLOSED,
        token=_token(ticket, answers, removed),
    )


def staff_fulfilment(*, actor, request):
    if _known_without_form(request):
        return None
    try:
        services.settle(actor, request)
    except ServiceRequest.DoesNotExist:
        return None
    if answers := _answers(request):
        return _staff_order(request, answers, _approval_evidence(request))


def portal_fulfilment(*, actor, request, with_lines=False):
    if _known_without_form(request):
        return None
    try:
        services.settle_portal(actor, request)
    except ServiceRequest.DoesNotExist:
        return None
    if answers := _answers(request):
        latest, status, review = _latest(request, answers)
        if with_lines:
            lines, _ = balances(request, answers, latest, review)
            return PortalOrder(status, lines)
        return status


def portal_order(*, actor, request):
    return portal_fulfilment(actor=actor, request=request, with_lines=True)


def describe_supplies(*, actor, ticket, history):
    """Only enrich the authorized ticket audit. Never copy item details to audit payloads."""
    events = {
        event.after["change_id"]: event
        for event in history
        if event.action == "request.fulfilment_changed" and event.after.get("change_id")
    }
    if events and is_supervisor(services.settle(actor, ticket)):
        describe_changes(ticket, events)


@acting_change
def change_fulfilment(
    *,
    actor,
    request,
    expected_revision,
    order_token,
    status,
    reason,
    quantities=None,
    reviewed=False,
):
    """Ticket lock serializes approval decisions, corrections and supplies.
    Lock the template before the category to keep field visibility stable."""
    ticket, actor = services.locked_staff_request(actor, request.pk)
    filled = getattr(ticket, "filled_form", None)
    if filled:
        share_lock(RequestTemplate, [filled.template_id])
    actor = services.settle(actor, ticket, hold_category=True)
    if is_system_account(actor):
        raise PermissionDenied
    if type(expected_revision) is not int or expected_revision != ticket.revision:
        raise ValidationError(services.STALE, code="stale")
    if ticket.status == Status.CLOSED:
        raise ValidationError("A closed ticket cannot change.")
    answers = _answers(ticket)
    if not answers:
        raise ValidationError("This ticket has no order to update.")
    evidence = _approval_evidence(ticket)
    order = _staff_order(ticket, answers, evidence)
    if (
        not isinstance(order_token, str)
        or not order_token.isascii()
        or not constant_time_compare(order_token, order.token)
    ):
        raise ValidationError(services.STALE, code="stale")
    if not isinstance(reason, str) or "\x00" in reason:
        raise ValidationError({"reason": "Enter a reason in plain text."})
    reason = services._reason(reason)
    if status in (*QUANTITIES, *FILLING) and not order.can_fill:
        raise ValidationError(
            {"status": "The current order needs approval before it can be filled."}
        )
    if not isinstance(status, str) or status not in dict(order.choices):
        raise ValidationError({"status": "Choose a different fulfilment action."})
    if order.needs_review and reviewed is not True:
        raise ValidationError(
            {"reviewed": "Check the earlier supplies against the corrected order."}
        )
    action = status if status in QUANTITIES else Action.STATUS
    totals, derived = apply_quantities(
        order.lines, action, {} if quantities is None else quantities
    )
    if derived:
        status = derived
    ends, skipped = evidence if derived else ([], [])
    change = FulfilmentChange.objects.create(
        ticket=ticket,
        ticket_revision=ticket.revision + 1,
        actor=actor,
        status=status,
        reason=reason,
        answer_ids=answers,
        approval_end_ids=ends,
        skipped_attempt_ids=skipped,
    )
    if derived or not order.legacy:
        FulfilmentLine.objects.bulk_create(
            [
                FulfilmentLine(
                    change=change,
                    answer_id=line.answer_id,
                    item_id=line.item_id,
                    action=action,
                    previous=line.supplied,
                    supplied=total,
                )
                for line, total in zip(order.lines, totals, strict=True)
            ]
        )
    services._event(
        ticket, actor, "fulfilment_changed", old=order.status, new=status, change_id=change.pk
    )
    record_event(
        actor=actor,
        action="request.fulfilment_changed",
        obj=ticket,
        before={"fulfilment": order.status},
        after={"fulfilment": status, "change_id": change.pk, "reviewed": order.needs_review},
        reason=reason,
    )
    services._save(ticket)
    return ticket
