"""Open dated tickets in order. The last committed occurrence is the schedule's cursor."""

from collections import Counter
from zoneinfo import ZoneInfo

from django.db import OperationalError, connection, transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from core.audit import record_event
from desk import pickups as intake
from jobs.actor import system_account
from jobs.locks import is_lock_unavailable
from routing import engine

from . import escalation
from .calendar import next_date, window
from .models import Occurrence, Schedule, Stop

BATCH_SIZE = 100
PER_SCHEDULE = 7


@transaction.atomic
def _generate(schedule_id, day):
    # Ordinary desk intake also locks directory, placement and rule configuration.
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '500ms'")
    schedule = Schedule.objects.select_for_update(nowait=True).get(pk=schedule_id)
    # Read both after acquiring the stop / generation lock, in fresh statements.
    if Stop.objects.filter(schedule=schedule).exists():
        return False
    last = schedule.occurrences.order_by("-service_date").values_list("service_date", flat=True)
    if day != next_date(schedule, last.first()):
        return False
    actor = system_account(nowait=True)
    if actor is None:
        return None
    starts_at, ends_at = window(schedule, day)
    ticket = intake._open(actor=actor, schedule=schedule, service_date=day)
    occurrence = Occurrence.objects.create(
        schedule=schedule,
        service_date=day,
        starts_at=starts_at,
        ends_at=ends_at,
        ticket=ticket,
        actor=actor,
    )
    record_event(
        actor=actor,
        obj=ticket,
        action="request.pickup_created",
        after={
            "schedule_id": schedule.pk,
            "occurrence_id": occurrence.pk,
            "service_date": day.isoformat(),
            "starts_at": starts_at.isoformat(),
            "ends_at": ends_at.isoformat(),
            "time_zone": schedule.time_zone,
        },
    )
    return True


def _generate_due(now):
    counts = Counter(generated=0, unavailable=0, busy=0)
    last = Occurrence.objects.filter(schedule=OuterRef("pk")).order_by("-service_date")
    schedules = (
        Schedule.objects.filter(stop__isnull=True)
        .only("weekdays", "first_on", "last_on", "time_zone")
        .annotate(last=Subquery(last.values("service_date")[:1]))
        # New schedules first, then rotate by latest insertion so backlogs get a fair turn.
        .order_by(Subquery(last.values("pk")[:1]).asc(nulls_first=True), "pk")
    )
    for schedule in schedules.iterator(chunk_size=BATCH_SIZE):
        today = timezone.localdate(now, timezone=ZoneInfo(schedule.time_zone))
        day = next_date(schedule, schedule.last)
        for _ in range(PER_SCHEDULE):
            if day is None or day > today:
                break
            try:
                generated = _generate(schedule.pk, day)
            except intake.Unavailable:
                counts["unavailable"] += 1
                break
            except (OperationalError, engine.Busy) as exc:
                if not isinstance(exc, engine.Busy) and not is_lock_unavailable(exc):
                    raise
                counts["busy"] += 1
                break
            if generated is None:  # Shared account creation is busy for every schedule.
                counts["busy"] += 1
                return counts
            if not generated:  # Stopped or already generated in another transaction.
                break
            counts["generated"] += 1
            if counts["generated"] == BATCH_SIZE:
                return counts
            day = next_date(schedule, day)
    return counts


def run_pickups(now=None):
    now = now or timezone.now()
    counts = _generate_due(now)
    counts.update(escalation.escalate_missed(now))
    return dict(counts)
