"""Periodic approver reminders and one supervisor escalation per open ask.

Intervals are elapsed hours from the ask. A delayed run covers only the latest interval,
so an outage cannot send a backlog. The job never changes the ticket or makes a decision.
"""

from collections import Counter
from datetime import UTC, timedelta

from django.db import OperationalError, models, transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone

from core.audit import record_event
from jobs.actor import system_account
from jobs.locks import is_lock_unavailable, share_lock

from .runtime_models import Attempt, State


class Reminder(models.Model):
    """A single fan-out to all current recipients. Period zero is the escalation."""

    attempt = models.ForeignKey(Attempt, on_delete=models.PROTECT)
    period = models.PositiveIntegerField()
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("attempt", "period"), name="approval_reminder_once")
        ]


def _periods(attempt, now):
    if attempt.due_at and now > attempt.due_at and not attempt.escalated:
        yield 0
    hours = attempt.slot.reminder_hours
    if hours:
        period = (now - attempt.asked_at) // timedelta(hours=hours)
        if period > (attempt.last_period or 0):
            yield period


def _scheduled():
    markers = Reminder.objects.filter(attempt=OuterRef("pk"))
    return (
        Attempt.objects.filter(current__state=State.WAITING)
        .select_related("slot")
        .annotate(
            escalated=Exists(markers.filter(period=0)),
            last_period=Subquery(markers.order_by("-period").values("period")[:1]),
        )
    )


def notice_reminders(now=None):
    now = (now or timezone.now()).astimezone(UTC)
    counts = Counter(reminders=0, escalations=0, notices=0)
    candidates = (
        _scheduled()
        .filter(Q(due_at__lt=now, escalated=False) | Q(slot__reminder_hours__isnull=False))
        .only("ticket_id", "asked_at", "due_at", "slot__reminder_hours")
    )
    actor = None
    for attempt in candidates.order_by("pk").iterator(chunk_size=500):
        if next(_periods(attempt, now), None) is None:
            continue
        actor = actor or system_account(nowait=True)
        if actor is None:
            counts["busy"] += 1
            continue
        try:
            counts.update(_notice_attempt(attempt.ticket_id, attempt.pk, actor, now))
        except OperationalError as exc:
            if not is_lock_unavailable(exc):
                raise
            counts["busy"] += 1
    return dict(counts)


@transaction.atomic
def _notice_attempt(ticket_id, attempt_id, actor, now):
    from desk.models import ServiceRequest
    from service_levels.rules import STOPPED_STATUSES

    from . import hooks

    ticket = (
        ServiceRequest.objects.select_for_update(skip_locked=True)
        .filter(pk=ticket_id)
        .exclude(status__in=STOPPED_STATUSES)
        .first()
    )
    if not ticket:
        return {"busy": 1}
    # Another job or a decision may have committed between selection and the ticket lock.
    attempt = (
        _scheduled()
        .select_related("current")
        .select_for_update(of=("self", "current"), skip_locked=True)
        .filter(pk=attempt_id, ticket=ticket)
        .first()
    )
    if not attempt:
        return {"busy": 1}

    attempt.ticket = ticket
    counts = Counter()
    share_lock(type(actor), [actor.pk], nowait=True, mode="key share")
    for period in _periods(attempt, now):
        count = hooks.remind(ticket, attempt, overdue=period == 0)
        if count is None:
            transaction.set_rollback(True)
            return {"busy": 1}
        reminder = Reminder.objects.create(attempt=attempt, period=period)
        record_event(
            actor=actor,
            action="approval.escalated" if period == 0 else "approval.reminded",
            obj=reminder,
            after={"attempt_id": attempt.pk, "period": period, "notices": count},
        )
        counts["escalations" if period == 0 else "reminders"] += 1
        counts["notices"] += count
    return counts
