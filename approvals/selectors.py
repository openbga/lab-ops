"""Ticket work can be narrower than normal access. It never grants other staff actions."""

from django.db.models import Case, Exists, OuterRef, Value, When

from desk.selectors import assigned_requests

from .runtime_models import Current, State

APPROVAL_RESULTS = (State.WAITING, State.APPROVED, State.DECLINED)
_APPROVED = {State.APPROVED, State.CHANGES}
_COMPLETE = _APPROVED | {State.SKIPPED}


def work_tickets(user):
    """Ordinary reads plus current approval or task assignments, without emergency access."""
    return assigned_requests(user)


def overall_state(states):
    """Only the result of the whole plan, without people, notes or individual steps."""
    states = set(states)
    if State.WAITING in states:
        return State.WAITING
    if State.DECLINED in states:
        return State.DECLINED
    if states & _APPROVED and states <= _COMPLETE:
        return State.APPROVED
    return ""


def client_state(ticket):
    return overall_state(ticket.approval_states.values_list("state", flat=True))


def with_approval_state(tickets):
    """Apply overall_state in SQL to already scoped tickets. Never join one row per step."""
    steps = Current.objects.filter(ticket_id=OuterRef("pk"))
    return tickets.annotate(
        approval_state=Case(
            When(Exists(steps.filter(state=State.WAITING)), then=Value(State.WAITING)),
            When(Exists(steps.filter(state=State.DECLINED)), then=Value(State.DECLINED)),
            When(
                Exists(steps.filter(state__in=_APPROVED))
                & ~Exists(steps.exclude(state__in=_COMPLETE)),
                then=Value(State.APPROVED),
            ),
            default=Value(""),
        )
    )
