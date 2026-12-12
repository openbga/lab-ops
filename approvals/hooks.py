"""Effects of a change to the approval plan, in the ticket's own transaction."""

from django.core.exceptions import ValidationError

from desk import notifications
from desk.models import AuthorCapacity, EntryKind
from service_levels import hooks as clocks


def plan_changed(ticket, actor, steps, previous):
    """Notify clients only when the whole plan changes result, including on correction."""
    from .runtime_models import State
    from .selectors import overall_state

    state = overall_state(step.state for step in steps)
    if not state or state == previous:
        return
    if state == State.APPROVED:
        from ticket_tasks.services import approved

        approved(ticket, actor)
    notifications.approval_changed(ticket, f"approval_{state}")


def wait_changed(ticket, actor, *, previous=None):
    # Recalculate for a *change* of priority only. A decision alone never resets a clock.
    changed = previous if previous and previous["priority"] != ticket.priority else None
    clocks.approval_changed(ticket, previous=changed)


def reply(ticket, actor, body):
    from desk.services import _write_entry

    if not ticket.client_id:
        raise ValidationError({"reply": "This ticket has no client organization."})
    entry = _write_entry(ticket, actor, EntryKind.REPLY, AuthorCapacity.LABORATORY, body)
    clocks.entry_added(ticket, entry)
    notifications.entry_added(ticket, entry)


def asked(ticket, attempt):
    from .notices import queue

    queue(ticket, attempt, "approval_asked")


def remind(ticket, attempt, *, overdue):
    from .notices import queue

    return queue(ticket, attempt, "approval_overdue" if overdue else "approval_reminder")
