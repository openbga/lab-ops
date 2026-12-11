"""Read-only progress from the record and its existing audit history."""

from . import services
from .models import Status

STATUS_EVENTS = {
    "nonconformance.status_changed",
    "nonconformance.closed",
    "nonconformance.reopened",
}


def stages(nc, events):
    """Each status and the latest date it was entered, where the record gives one."""
    reached = {Status.OPEN: nc.raised_at}
    for event in events:
        if event.action in STATUS_EVENTS:
            status = (event.after or {}).get("status")
            if status in Status.values and status != (event.before or {}).get("status"):
                reached[status] = event.occurred_at
    if nc.closed_at:
        reached[Status.CLOSED] = nc.closed_at
    return [(status, label, reached.get(status)) for status, label in Status.choices]


def closing_hint(nc, *, user, supervisor, close_refusal, open_count, overdue_label, decision):
    if nc.is_closed:
        return ""
    # Use the same first requirement as closing itself. Readers unable to sign can still see
    # what work the record needs before an eligible supervisor can close it.
    if supervisor and nc.owner_id != user.pk:
        return _with_overdue(close_refusal, overdue_label)
    refusal = services.closing_work_refusal(nc, open_count, decision)
    if refusal:
        return _with_overdue(refusal, overdue_label)
    return close_refusal or "A supervisor who is not its owner closes the record."


def _with_overdue(refusal, overdue_label):
    if refusal == services.OPEN_ACTIONS_REFUSAL and overdue_label:
        return f"{refusal} {overdue_label.capitalize()}."
    return refusal
