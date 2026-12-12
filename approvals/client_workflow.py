"""Client decisions use the same locked ticket, evidence, routing and hooks as staff decisions."""

from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError

from accounts.acting import acting_change
from clients.approvers import hold_approvers
from desk.portal_scope import portal_requests
from desk.selectors import locked_in_scope, staff_requests
from desk.services import STALE, current_staff, record_related_event, settle, settle_portal
from jobs.locks import is_lock_unavailable, share_lock
from request_forms.models import TemplateField
from taxonomy.models import RequestCategory

from . import eligibility, hooks, workflow
from .runtime_models import Current, End, Outcome, Slot, State


def _hold(model, pk):
    try:
        share_lock(model, [pk], nowait=True)
    except OperationalError as exc:
        if is_lock_unavailable(exc):
            raise ValidationError("Ticket settings are changing. Reload and try again.") from exc
        raise


def _locked(actor, ticket, expected_revision, attempt_id, *, external):
    if external:
        actor = current_staff(actor)
        scope = eligibility._ordinary_tickets(actor)
    else:
        scope = portal_requests(actor)
    ticket = locked_in_scope(scope, ticket.pk)
    steps = workflow._steps(ticket)
    current = next((step for step in steps if step.state == State.WAITING), None)
    if (
        type(expected_revision) is not int
        or ticket.revision != expected_revision
        or type(attempt_id) is not int
        or current is None
        or current.attempt_id != attempt_id
    ):
        raise ValidationError(STALE)
    if not current.slot.client_approval or not ticket.client_id:
        raise PermissionDenied
    if ticket.status not in eligibility.WORKABLE:
        raise ValidationError("Reopen the ticket before changing its approvals.")
    if current.slot.amount_field_id:
        _hold(TemplateField, current.slot.amount_field_id)
    approvers = hold_approvers(ticket)
    if external:
        actor = settle(actor, ticket)
        if approvers:
            raise PermissionDenied("A portal approver can decide this step.")
    else:
        actor = settle_portal(actor, ticket)
        if actor not in approvers:
            raise PermissionDenied("You cannot decide this approval.")
    if current.slot.amount_field_id and eligibility.current_amount(current.slot) is None:
        raise ValidationError("The laboratory needs to supply a visible amount before a decision.")
    return actor, ticket, steps, current


def _outcome(value):
    if value not in (Outcome.APPROVED, Outcome.DECLINED):
        raise ValidationError({"outcome": "Choose approved or declined."})
    return value


def _required(model, field, value):
    value = (value or "").strip()
    limit = model._meta.get_field(field).max_length
    if not value:
        raise ValidationError({field: "This field is required."})
    if limit and len(value) > limit:
        raise ValidationError({field: f"Enter at most {limit} characters."})
    return value


@acting_change
def decide(*, actor, ticket, expected_revision, attempt_id, outcome, reason):
    actor, ticket, steps, current = _locked(
        actor, ticket, expected_revision, attempt_id, external=False
    )
    return workflow._finish(
        ticket, actor, steps, current, _outcome(outcome), workflow._reason(reason)
    )


@acting_change
def record_external(
    *, actor, ticket, expected_revision, attempt_id, outcome, reason, received_from, received_via
):
    actor, ticket, steps, current = _locked(
        actor, ticket, expected_revision, attempt_id, external=True
    )
    return workflow._finish(
        ticket,
        actor,
        steps,
        current,
        _outcome(outcome),
        workflow._reason(reason),
        received_from=_required(End, "received_from", received_from),
        received_via=_required(End, "received_via", received_via),
    )


@acting_change
def request_change(*, actor, ticket, expected_revision, name, instructions):
    actor = current_staff(actor)
    ticket = locked_in_scope(staff_requests(actor), ticket.pk)
    steps = workflow._steps(ticket)
    _hold(RequestCategory, ticket.category_id)
    actor = settle(actor, ticket)
    if type(expected_revision) is not int or ticket.revision != expected_revision:
        raise ValidationError(STALE)
    if not eligibility.can_request_change(actor, ticket):
        raise PermissionDenied("You cannot request client approval on this ticket.")
    # Positions 1 to 3 are reserved for configured steps. New requests always append.
    position = max(3, steps[-1].slot.position if steps else 0) + 1
    slot = Slot.objects.create(
        ticket=ticket,
        position=position,
        key=f"change-{uuid4().hex}",
        name=_required(Slot, "name", name),
        instructions=_required(Slot, "instructions", instructions),
        client_approval=True,
        people_ids=[],
        conditions={},
    )
    record_related_event(
        actor=actor,
        request=ticket,
        action="approval.client_change",
        slot_id=slot.pk,
        step_key=slot.key,
    )
    current = Current(ticket=ticket, slot=slot)
    workflow._plan(ticket, actor, [*steps, current], [current])
    hooks.wait_changed(ticket, actor)
    return ticket
