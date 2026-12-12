"""Sequential ticket approvals. Intake and correction run inside the form service's
transaction. Every independent action holds its actor, then the ticket, before reading
the current pointers. Continuations use the pinned plan, with live visibility and access checks.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError
from django.db.models import OuterRef
from django.http import Http404
from django.utils import timezone

from accounts.acting import acting_change
from core.signing import signing_attempt
from desk.models import ServiceRequest
from desk.selectors import locked_in_scope
from desk.services import STALE, created_in_current_transaction, current_staff, record_related_event
from jobs.locks import is_lock_unavailable, share_lock
from request_forms.models import FieldValue
from routing import actions, conditions
from routing.facts import ticket_facts
from routing.locks import hold_rules
from taxonomy.models import RequestCategory
from teams.models import Team

from . import eligibility, signing
from .models import Step
from .runtime_models import HUMAN, Attempt, Current, End, Outcome, Slot, State

PENDING = (State.QUEUED, State.WAITING, State.SKIPPED)
CORRECTED = "The answers used by this step changed."
EARLIER = "An earlier step now needs a decision."


@dataclass(frozen=True)
class Selection:
    needed: bool
    people_ids: list[int]
    team_id: int | None
    row_id: int | None
    answer_ids: list[int]


def _answers(ticket):
    """Only IDs, including a cleared value. Display uses current and recorded visibility."""
    return dict(
        FieldValue.objects.filter(filled_form__request=ticket, superseded_at=None).values_list(
            "field_id", "pk"
        )
    )


def _inputs(slot):
    keys = set(conditions.test_fields(slot.conditions)) if slot.conditions else set()
    if slot.version_id:
        keys.update(slot.version.columns)
    inputs = {int(key.split(".")[1]) for key in keys if key.startswith("answer.")}
    if slot.amount_field_id:
        inputs.add(slot.amount_field_id)
    return inputs


def _evaluate(slot, facts, answers):
    inputs = _inputs(slot)
    evidence = [pk for field, pk in answers.items() if field in inputs]
    needed = not slot.conditions or conditions.matches(slot.conditions, facts)
    if slot.version_id:
        from decision_tables.approvers import lookup

        row = lookup(slot.version, facts) if needed else None
        if row is None:
            return Selection(False, [], None, None, evidence)
        return Selection(True, row.approver_ids, row.team_id, row.pk, evidence)
    return Selection(needed, slot.people_ids, slot.team_id, None, evidence)


def _selection(attempt):
    return Selection(
        attempt.state != State.SKIPPED,
        attempt.people_ids,
        attempt.team_id,
        attempt.row_id,
        attempt.answer_ids,
    )


def _record(current, actor, state, selection, reason):
    """Append the evaluation and move the pointer. Start time belongs to the ask alone."""
    from .deadlines import due_at

    asked = timezone.now() if state == State.WAITING else None
    slot = current.slot
    due = due_at(asked, slot.target_hours, slot.calendar) if asked else None
    current.attempt = Attempt.objects.create(
        ticket=current.ticket,
        ticket_revision=current.ticket.revision,
        actor=actor,
        slot=slot,
        state=state,
        asked_at=asked,
        due_at=due,
        people_ids=selection.people_ids,
        team_id=selection.team_id,
        row_id=selection.row_id,
        answer_ids=selection.answer_ids,
        reason=reason,
    )
    current.state = state
    current.save()


def _end(
    current, actor, outcome, reason, answer_ids, *, sign_off=None, received_from="", received_via=""
):
    End.objects.create(
        attempt=current.attempt,
        actor=actor,
        ticket_revision=current.ticket.revision,
        outcome=outcome,
        reason=reason,
        answer_ids=list(answer_ids),
        sign_off=sign_off,
        received_from=received_from,
        received_via=received_via,
    )


def _needs_new_approval(current, answers):
    """Compare to the answer actually approved, never the last correction or first ask."""
    answer_id = answers.get(current.slot.amount_field_id)
    approved_ids = current.attempt.end.answer_ids
    if not answer_id or answer_id in approved_ids:
        return False
    rows = eligibility.visible_answers(current.ticket_id, current.slot.amount_field_id)
    amount = rows.filter(pk=answer_id).first()
    if amount is None:
        # A cleared field has no increase. An unseen replacement, however, cannot
        # safely inherit approval. Check for its existence without reading its value.
        return FieldValue.objects.filter(pk=answer_id, value__isnull=False).exists()
    approved = rows.filter(pk__in=approved_ids).first()
    return approved is None or Decimal(amount.value) > Decimal(approved.value) + current.slot.margin


def _plan(ticket, actor, steps, evaluate, reason="", *, check_margins=()):
    """Evaluate all affected slots first. Free the old wait before installing the new
    one. A correction that still selects the same row preserves its deadline and notices.
    """
    from . import hooks
    from .selectors import overall_state

    previous = overall_state(step.state for step in steps)
    facts, answers = ticket_facts(ticket), _answers(ticket)
    changes = []
    first = True
    for current in steps:
        if current in check_margins:
            selection = _evaluate(current.slot, facts, answers)
            if not selection.needed or not _needs_new_approval(current, answers):
                continue
        elif current in evaluate:
            selection = _evaluate(current.slot, facts, answers)
            if current.state in HUMAN and not selection.needed:
                raise ValidationError("The current answers no longer call for this step.")
        elif current.state in PENDING:
            selection = _selection(current.attempt)
        else:
            continue
        state = State.SKIPPED
        if selection.needed:
            state = State.WAITING if first else State.QUEUED
            first = False
        if current.state == state:
            if current not in evaluate:
                continue
            if state == State.WAITING and selection.row_id == current.attempt.row_id:
                continue
        if ticket.status not in eligibility.WORKABLE:
            if selection.needed:
                raise ValidationError(
                    "Reopen this ticket before a change that needs client approval."
                )
            continue
        changes.append((current, state, selection))

    # An earlier newly needed slot can displace a wait even when none of that
    # later slot's own inputs changed. Retain its evaluation for resumption.
    asked = None
    for current, state, selection in sorted(changes, key=lambda change: change[1] == State.WAITING):
        why = EARLIER if current.state == State.WAITING and state == State.QUEUED else reason
        if current.state == State.WAITING:
            _end(current, actor, Outcome.SUPERSEDED, why, answers.values())
        _record(current, actor, state, selection, why)
        if state == State.WAITING:
            asked = current.attempt
    if asked:
        hooks.asked(ticket, asked)
    hooks.plan_changed(ticket, actor, steps, previous)


def start(ticket, actor):
    """Intake only, after creation rules. A dormant preset contributes no live slot."""
    if not hasattr(ticket, "filled_form"):
        return
    if not created_in_current_transaction(ticket):
        raise RuntimeError("Start approvals inside ticket creation.")
    hold_rules()
    template_id = ticket.filled_form.template_id
    recipients = Step.people.through.objects.filter(step_id=OuterRef("pk")).order_by("user_id")
    steps = (
        Step.objects.filter(template_id=template_id, active=True)
        .select_related("table__current_version", "calendar")
        .annotate(people_ids=ArraySubquery(recipients.values("user_id")))
    )
    slots = []
    for step in steps:
        if step.client_approval:
            if not ticket.client_id:
                continue
            if step.people_ids:
                raise ValidationError("A client approval cannot also name staff.")
            if (
                step.amount_field_id
                and not eligibility.amount_fields(template_id)
                .filter(pk=step.amount_field_id)
                .exists()
            ):
                raise ValidationError("This form needs a client-visible number for approval.")
        elif step.preset and not (step.people_ids or step.team_id or step.table_id):
            continue
        if step.table_id and (
            step.table.template_id != template_id
            or step.table.purpose != step.table.Purpose.APPROVERS
            or not step.table.current_version_id
            or step.table.current_version.table_id != step.table_id
        ):
            raise ValidationError("This form needs a published approval table of its own.")
        slots.append(
            Slot(
                ticket=ticket,
                step=step,
                step_revision=step.revision,
                key=step.key,
                name=step.name,
                position=step.position,
                instructions=step.instructions,
                client_approval=step.client_approval,
                require_signature=step.require_signature,
                amount_field_id=step.amount_field_id,
                margin=step.margin,
                conditions=step.conditions,
                people_ids=step.people_ids,
                team_id=step.team_id,
                version=step.table.current_version if step.table_id else None,
                calendar=step.calendar,
                target_hours=step.target_hours,
                reminder_hours=step.reminder_hours,
            )
        )
    if slots:
        Slot.objects.bulk_create(slots)
        plan = [Current(ticket=ticket, slot=slot) for slot in slots]
        _plan(ticket, actor, plan, plan)


def _steps(ticket):
    return list(
        ticket.approval_states.all()
        .select_for_update(of=("self",))
        .select_related("slot__version", "slot__calendar", "attempt")
        .order_by("slot__position")
    )


def corrected(ticket, actor, changed_field_ids):
    """The form service already advanced the ticket and dispatched correction rules."""
    steps = _steps(ticket)
    if any(step.state in (State.DECLINED, State.WITHDRAWN) for step in steps):
        return
    changed = set(changed_field_ids)
    affected = [
        step
        for step in steps
        if (ticket.status in eligibility.WORKABLE or step.slot.client_approval)
        and changed.intersection(_inputs(step.slot))
    ]
    pending = [step for step in affected if step.state in PENDING]
    margins = _approved_with_margin(affected)
    if pending or margins:
        waiting = next((row for row in pending if row.state == State.WAITING), None)
        _plan(ticket, actor, steps, pending, CORRECTED, check_margins=margins)
        # An amount can be supplied after intake. Preserve the existing wait and its
        # deadline, but notify the client when a previously blocked decision opens.
        if waiting and waiting.state == State.WAITING and waiting.slot.amount_field_id in changed:
            _notify_visible_amount(ticket, waiting)


def _notify_visible_amount(ticket, current):
    from . import hooks

    visible = eligibility.visible_answers(ticket.pk, current.slot.amount_field_id)
    previous = visible.filter(superseded_at=None).values_list("replaces_id", flat=True).first()
    if previous is None:
        if not visible.filter(superseded_at=None).exists():
            return
    elif visible.filter(pk=previous).exists():
        return
    hooks.asked(ticket, current.attempt)


def _approved_with_margin(steps):
    return [step for step in steps if step.state == State.APPROVED and step.slot.margin is not None]


def ensure_resolvable(ticket):
    if Current.objects.filter(ticket=ticket, state=State.WAITING).exists():
        raise ValidationError("A decision is still needed. Finish or withdraw the approval first.")


def _locked(actor, ticket, expected_revision, attempt_id, allowed):
    from .selectors import work_tickets

    actor = current_staff(actor)
    ticket = locked_in_scope(work_tickets(actor), ticket.pk)
    steps = _steps(ticket)
    current = next((step for step in steps if step.attempt_id == attempt_id), None)
    if (
        type(expected_revision) is not int
        or type(attempt_id) is not int
        or ticket.revision != expected_revision
        or current is None
    ):
        raise ValidationError(STALE)
    if ticket.status not in eligibility.WORKABLE:
        raise ValidationError("Reopen the ticket before changing its approvals.")
    # The actor gate holds memberships, but the team's activity and category
    # restriction can change separately. Never wait for setup under a ticket lock.
    try:
        share_lock(RequestCategory, [ticket.category_id], nowait=True)
        share_lock(Team, [current.attempt.team_id], nowait=True)
    except OperationalError as exc:
        if is_lock_unavailable(exc):
            raise ValidationError("Someone is editing the category or team. Try again.") from exc
        raise
    current.attempt.ticket = ticket
    current.attempt.slot = current.slot
    if not work_tickets(actor).filter(pk=ticket.pk).exists() or not allowed(actor, current.attempt):
        raise PermissionDenied("You cannot take this approval action.")
    return actor, ticket, steps, current


def _reason(value, required=True):
    value = (value or "").strip()
    if required and not value:
        raise ValidationError({"reason": "A reason is required."})
    return value


def _event(ticket, actor, current, action, outcome, sign_off=None):
    record_related_event(
        actor=actor,
        request=ticket,
        action=action,
        attempt_id=current.attempt_id,
        step_key=current.slot.key,
        outcome=outcome,
        **({"sign_off_id": sign_off.pk} if sign_off else {}),
    )


def _finish(
    ticket,
    actor,
    steps,
    current,
    outcome,
    reason,
    reply="",
    *,
    signed=None,
    received_from="",
    received_via="",
):
    from . import hooks

    decision = outcome in HUMAN
    action = "approval.decided" if decision else "approval.withdrawn"
    previous = {"priority": ticket.priority}
    sign_off, answer_ids = signed if signed else (None, _answers(ticket).values())
    _event(ticket, actor, current, action, outcome, sign_off)
    _end(
        current,
        actor,
        outcome,
        reason,
        answer_ids,
        sign_off=sign_off,
        received_from=received_from,
        received_via=received_via,
    )
    current.state = outcome
    current.save(update_fields=["state"])
    if decision:
        actions.approval_decided(ticket, actor=actor, outcome=outcome, step_key=current.slot.key)
    if outcome in (Outcome.DECLINED, Outcome.WITHDRAWN):
        Current.objects.filter(ticket=ticket, state=State.QUEUED).update(state=State.STOPPED)
    else:
        queued = next((step for step in steps if step.state == State.QUEUED), None)
        if queued:
            _record(queued, actor, State.WAITING, _selection(queued.attempt), "")
            hooks.asked(ticket, queued.attempt)
    hooks.wait_changed(ticket, actor, previous=previous if decision else None)
    if reply:
        hooks.reply(ticket, actor, reply)
    hooks.plan_changed(ticket, actor, steps, State.WAITING)
    return ticket


def _decide(
    actor, ticket, expected_revision, attempt_id, outcome, reason, reply, confirmation=None
):
    actor, ticket, steps, current = _locked(
        actor, ticket, expected_revision, attempt_id, eligibility.can_decide
    )
    if current.slot.require_signature != (confirmation is not None):
        raise ValidationError("Use the decision form for this step's signature requirement.")
    if outcome not in HUMAN:
        raise ValidationError({"outcome": "Choose an approval decision."})
    reason = _reason(reason, required=outcome != Outcome.APPROVED)
    reply = (reply or "").strip()
    if reply and not eligibility.can_reply(actor, current.attempt):
        raise PermissionDenied("A client reply requires ordinary access to the ticket.")
    signed = None
    if confirmation is not None:
        signed = signing.sign_locked(
            actor=actor,
            attempt=current.attempt,
            outcome=outcome,
            reason=reason,
            **confirmation,
        )
    return _finish(ticket, actor, steps, current, outcome, reason, reply, signed=signed)


@acting_change
def decide(*, actor, ticket, expected_revision, attempt_id, outcome, reason="", reply=""):
    return _decide(actor, ticket, expected_revision, attempt_id, outcome, reason, reply)


@signing_attempt
@acting_change
def sign_decision(
    *,
    actor,
    ticket,
    expected_revision,
    attempt_id,
    outcome,
    reason="",
    reply="",
    shown_digest,
    proof,
    request_ref="",
):
    try:
        return _decide(
            actor,
            ticket,
            expected_revision,
            attempt_id,
            outcome,
            reason,
            reply,
            confirmation={"shown_digest": shown_digest, "proof": proof, "request_ref": request_ref},
        )
    except ServiceRequest.DoesNotExist:
        # Record a refusal too when ticket access ended after the signing form was read.
        raise Http404 from None


@acting_change
def withdraw(*, actor, ticket, expected_revision, attempt_id, reason):
    actor, ticket, steps, current = _locked(
        actor, ticket, expected_revision, attempt_id, eligibility.can_withdraw
    )
    return _finish(ticket, actor, steps, current, Outcome.WITHDRAWN, _reason(reason))


@acting_change
def ask_again(*, actor, ticket, expected_revision, attempt_id, reason):
    from . import hooks

    actor, ticket, steps, current = _locked(
        actor, ticket, expected_revision, attempt_id, eligibility.can_ask_again
    )
    reason = _reason(reason)
    _event(ticket, actor, current, "approval.requested", "requested")
    evaluate = [current]
    if current.state == State.DECLINED:
        # A decline froze all later work. Answers could have changed in the meantime,
        # including those which originally made a later step unnecessary.
        evaluate.extend(step for step in steps if step.state in (State.STOPPED, State.SKIPPED))
    margins = _approved_with_margin(steps) if current.state == State.DECLINED else []
    _plan(ticket, actor, steps, evaluate, reason, check_margins=margins)
    hooks.wait_changed(ticket, actor, previous=None)
    return ticket
