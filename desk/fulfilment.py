"""Whole-order status on the current, client-visible item answers of a ticket."""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.acting import acting_change
from approvals.models import State
from core.audit import record_event
from jobs.actor import is_system_account
from jobs.locks import share_lock
from request_forms.models import CLIENT_SEES, FieldKind, FieldValue, RequestTemplate

from . import services
from .models import FulfilmentChange, FulfilmentStatus, ServiceRequest, Status

FILLING = (FulfilmentStatus.PARTLY_FILLED, FulfilmentStatus.FILLED)


@dataclass(frozen=True)
class StaffFulfilment:
    status: FulfilmentStatus
    needs_review: bool
    can_fill: bool
    can_edit: bool
    token: str

    @property
    def choices(self):
        return tuple(
            (option.value, option.label)
            for option in FulfilmentStatus
            if option != self.status and (self.can_fill or option not in FILLING)
        )


def _answers(ticket):
    # Normalization stores empty lists as SQL NULL. Read only IDs, even when
    # answer encryption is enabled. Retirement preserves the captured order.
    return list(
        FieldValue.objects.filter(
            filled_form__request=ticket,
            superseded_at=None,
            value__isnull=False,
            kind=FieldKind.ITEMS,
            field__kind=FieldKind.ITEMS,
            audience__in=CLIENT_SEES,
            field__audience__in=CLIENT_SEES,
            holds_patient_information=False,
            field__holds_patient_information=False,
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _status(ticket, answers):
    latest = (
        ticket.fulfilment_changes.order_by("-ticket_revision")
        .values_list("status", "answer_ids")
        .first()
    )
    if latest and latest[1] == answers:
        return FulfilmentStatus(latest[0]), False
    return FulfilmentStatus.REQUESTED, latest is not None


def _approval_evidence(ticket, answers):
    """Use the pinned slots, including one-off steps. A missing current pointer
    or a decision on older item rows cannot authorize filling this order."""
    ends, skipped = [], []
    for state, attempt, outcome, end, approved in ticket.approval_slots.values_list(
        "current__state",
        "current__attempt_id",
        "current__attempt__end__outcome",
        "current__attempt__end__pk",
        "current__attempt__end__answer_ids",
    ):
        if state == State.SKIPPED:
            skipped.append(attempt)
        elif (
            state in (State.APPROVED, State.CHANGES)
            and outcome == state
            and set(answers).issubset(approved)
        ):
            ends.append(end)
        else:
            return None
    return ends, skipped


def _token(ticket, answers):
    # A setup edit can change the visible set without touching the ticket.
    return salted_hmac(
        "desk.fulfilment", f"{ticket.pk}/{ticket.revision}/{answers}", algorithm="sha256"
    ).hexdigest()


def _known_without_form(ticket):
    # Avoid additional work for ordinary detail pages which loaded no form.
    return (
        ServiceRequest.filled_form.is_cached(ticket)
        and getattr(ticket, "filled_form", None) is None
    )


def staff_fulfilment(*, actor, request):
    if _known_without_form(request):
        return None
    try:
        services.settle(actor, request)
    except ServiceRequest.DoesNotExist:
        return None
    answers = _answers(request)
    if not answers:
        return None
    status, review = _status(request, answers)
    return StaffFulfilment(
        status=status,
        needs_review=review,
        can_fill=_approval_evidence(request, answers) is not None,
        can_edit=request.status != Status.CLOSED,
        token=_token(request, answers),
    )


def portal_fulfilment(*, actor, request):
    if _known_without_form(request):
        return None
    try:
        services.settle_portal(actor, request)
    except ServiceRequest.DoesNotExist:
        return None
    answers = _answers(request)
    return _status(request, answers)[0] if answers else None


@acting_change
def change_fulfilment(*, actor, request, expected_revision, order_token, status, reason):
    """The ticket lock serializes corrections, approval actions and fulfilment.
    Hold the template too, before the category, to keep field visibility stable."""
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
    if (
        not isinstance(order_token, str)
        or not order_token.isascii()
        or not constant_time_compare(order_token, _token(ticket, answers))
    ):
        raise ValidationError(services.STALE, code="stale")
    if not isinstance(reason, str) or "\x00" in reason:
        raise ValidationError({"reason": "Enter a reason in plain text."})
    reason = services._reason(reason)
    previous, _ = _status(ticket, answers)
    if status not in FulfilmentStatus.values or status == previous:
        raise ValidationError({"status": "Choose a different fulfilment status."})
    ends, skipped = [], []
    if status in FILLING:
        evidence = _approval_evidence(ticket, answers)
        if evidence is None:
            raise ValidationError(
                {"status": "The current order needs approval before it can be filled."}
            )
        ends, skipped = evidence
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
    services._event(
        ticket, actor, "fulfilment_changed", old=previous, new=status, change_id=change.pk
    )
    record_event(
        actor=actor,
        action="request.fulfilment_changed",
        obj=ticket,
        before={"fulfilment": previous},
        after={"fulfilment": status, "change_id": change.pk},
        reason=reason,
    )
    services._save(ticket)
    return ticket
