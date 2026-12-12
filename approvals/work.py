"""Staff approval queues and approval panels on an already authorized ticket."""

from dataclasses import dataclass

from django.db.models import Case, F, Q, When
from django.utils import timezone

from clients.approvers import can_approve, eligible_approvers
from desk.permissions import is_supervisor
from desk.selectors import staff_requests
from request_forms import kinds
from request_forms.models import FieldValue
from request_forms.protection import read as read_answer
from teams.models import Team

from . import eligibility, signing
from .runtime_models import HUMAN, Attempt, State
from .selectors import work_tickets


def _waiting(tickets):
    return Attempt.objects.filter(ticket__in=tickets, current__state=State.WAITING).order_by(
        "due_at", "pk"
    )


def todo(user):
    """At most one wait per ticket. Check both current assignment and ticket visibility."""
    return _waiting(work_tickets(user)).filter(ticket_id__in=eligibility.assigned(user))


def overseen_teams(user):
    if is_supervisor(user):
        return Team.objects.all()
    return Team.objects.filter(memberships__user=user, memberships__is_lead=True)


def for_team(user, team=None):
    """Oversight uses normal ticket access, never temporary work or emergency access."""
    teams = overseen_teams(user)
    if team is not None:
        teams = teams.filter(pk=team.pk)
    return _waiting(staff_requests(user)).filter(ticket__team__in=teams)


def overdue(attempts, now=None):
    return attempts.filter(due_at__lt=now or timezone.now())


@dataclass(frozen=True)
class ClientReview:
    """The entire step summary that can enter a client template."""

    attempt_id: int
    name: str
    instructions: str
    amount_label: str = ""
    amount: str = ""


def client_review(attempt):
    slot = attempt.slot
    if not slot.client_approval:
        return None
    if slot.amount_field_id:
        amount = eligibility.current_amount(slot)
        if amount is None:
            return None
        return ClientReview(attempt.pk, slot.name, slot.instructions, amount.label, amount.value)
    return ClientReview(attempt.pk, slot.name, slot.instructions)


def portal_review(user, ticket):
    """Only for a ticket already read through portal_requests in this reading."""
    if ticket.status not in eligibility.WORKABLE:
        return None
    attempt = (
        ticket.approval_attempts.select_related("slot")
        .filter(current__state=State.WAITING, slot__client_approval=True)
        .first()
    )
    if attempt and can_approve(user, ticket):
        return client_review(attempt)
    return None


@dataclass
class History:
    attempt: Attempt
    answers: list
    corrected: bool
    signature_intact: bool | None = None
    withheld: bool = False


@dataclass
class StepView:
    attempt: Attempt
    history: list[History]
    overdue: bool = False
    stranded: bool = False
    decide: bool = False
    withdraw: bool = False
    ask_again: bool = False
    review: ClientReview | None = None
    record_external: bool = False

    @property
    def corrected(self):
        return self.history[-1].corrected

    @property
    def signature_intact(self):
        return self.history[-1].signature_intact

    @property
    def tone(self):
        return {
            State.WAITING: "warning",
            State.APPROVED: "success",
            State.CHANGES: "success",
            State.DECLINED: "danger",
        }.get(self.attempt.current.state, "neutral")


def _answers(ticket, attempts, signed):
    """Bind historical answers to this ticket. Never fetch protected values, even
    for staff who can use the audited reveal on the ticket's current answers.
    """
    selected = set()
    compare = False
    for attempt in attempts:
        end = getattr(attempt, "end", None)
        if end and end.outcome in HUMAN:
            compare = True
            selected.update(signed.get(attempt.pk, end.answer_ids) or ())
        else:
            selected.update(attempt.answer_ids)
    if not selected and not compare:
        return set(), {}
    visible = Q(
        pk__in=selected, holds_patient_information=False, field__holds_patient_information=False
    )
    if signed:
        from request_forms.record_history import ordinary_values

        visible &= Q(pk__in=ordinary_values(ticket.filled_form).values("pk"))
    rows = (
        FieldValue.objects.filter(
            Q(pk__in=selected) | Q(superseded_at=None), filled_form__request=ticket
        )
        .annotate(allowed=visible, shown=Case(When(visible, then=F("value"))))
        .values_list("pk", "superseded_at", "label", "kind", "allowed", "shown")
    )
    current = set()
    answers = {}
    for pk, superseded, label, kind, allowed, value in rows:
        if superseded is None:
            current.add(pk)
        if allowed:
            answers[pk] = (label, kinds.display(kind, read_answer(value)) or ["No answer"])
    return current, answers


def steps(user, ticket, *, emergency=False):
    """Draw within the ticket's single reading. Fetch every attempt in one query,
    including decisions, source references and their authors.
    """
    attempts = list(
        ticket.approval_attempts.select_related(
            "slot", "actor", "end__actor", "end__sign_off", "current"
        )
        .annotate(row_number=F("row__number"), version_number=F("slot__version__number"))
        .order_by("slot__position", "pk")
    )
    if not attempts:
        return []
    # An invalid signature gives no answers. Reclassification can remove an
    # answer from the page, never add one the signer did not see.
    signed = {
        attempt.pk: signing.shown_ids(attempt.end)
        for attempt in attempts
        if hasattr(attempt, "end")
        and attempt.end.outcome in HUMAN
        and (attempt.slot.require_signature or attempt.end.sign_off_id)
    }
    current, answers = _answers(ticket, attempts, signed)
    history = []
    panels = []
    now = timezone.now()
    for attempt in attempts:
        attempt.ticket = ticket
        end = getattr(attempt, "end", None)
        decision = end and end.outcome in HUMAN
        ids = end.answer_ids if decision else attempt.answer_ids
        visible = signed.get(attempt.pk, ids) or ()
        intact = signed[attempt.pk] is not None if attempt.pk in signed else None
        displayed = [answers[i] for i in visible if i in answers]
        history.append(
            History(
                attempt,
                displayed,
                bool(decision and set(ids) != current),
                signature_intact=intact,
                withheld=bool(intact and len(displayed) < len(ids)),
            )
        )
        if not hasattr(attempt, "current"):
            continue
        panel = StepView(attempt, history)
        panels.append(panel)
        history = []
        if attempt.current.state == State.WAITING:
            panel.overdue = bool(attempt.due_at and attempt.due_at < now)
            if attempt.slot.client_approval:
                panel.review = client_review(attempt)
                panel.stranded = not eligible_approvers(ticket).exists()
                if not emergency and panel.stranded and panel.review:
                    panel.record_external = eligibility.can_record_external(user, attempt)
            else:
                panel.stranded = not eligibility.approvers(attempt).exists()
                if not emergency:
                    panel.decide = eligibility.can_decide(user, attempt)
            if not emergency:
                panel.withdraw = eligibility.can_withdraw(user, attempt)
        elif not emergency and attempt.current.state in HUMAN:
            panel.ask_again = eligibility.can_ask_again(user, attempt)
    return panels
