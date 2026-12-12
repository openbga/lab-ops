"""Live monthly figures under the same access and calendar rules as the desk reports."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db.models import Count
from django.utils import timezone

from core.concurrency import one_reading
from desk.date_filters import between_dates
from desk.problem_reasons.models import CATEGORY_KEYS
from desk.reporting import Month, complaint_counts, target_counts
from desk.selectors import staff_requests

from .indicator_models import PERCENTAGES, Direction, IndicatorValue, Measure
from .indicator_periods import period_for
from .indicators import visible_indicators
from .selectors import staff_nonconformances


@dataclass(frozen=True)
class MonthlyReading:
    month: date
    value: Decimal | None
    met: bool | None
    numerator: int | None = None
    denominator: int | None = None
    manual: IndicatorValue | None = None


def _met(indicator, value, scale=1):
    if value is None:
        return None
    target = indicator.target * scale
    return value >= target if indicator.direction == Direction.MINIMUM else value <= target


def _rates(tickets, indicator, months, now):
    if indicator.measure == Measure.RESPONSES:
        field, result = "clock__first_response_due_at", "response"
    else:
        field, result = "resolved_at", "resolution"
    aggregates = {}
    for i, month in enumerate(months):
        counts = target_counts(month, now)
        aggregates[f"met{i}"] = counts[f"{result}_met"]
        aggregates[f"missed{i}"] = counts[f"{result}_missed"]
    totals = tickets.filter(between_dates(field, months[0].start, months[-1].end)).aggregate(
        **aggregates
    )
    for i, month in enumerate(months):
        met = totals[f"met{i}"]
        total = met + totals[f"missed{i}"]
        # Compare the fraction before rounding it for display.
        value = round(Decimal(100 * met) / total, 2) if total else None
        passed = _met(indicator, 100 * met, total) if total else None
        yield MonthlyReading(month.start, value, passed, met, total)


def _counts(records, indicator, months):
    field = "raised_at" if indicator.measure == Measure.NONCONFORMANCES else "created_at"
    aggregates = {
        f"count{i}": (
            complaint_counts(month)["complaints_opened"]
            if indicator.measure == Measure.COMPLAINTS
            else Count("pk", filter=month.dates(field))
        )
        for i, month in enumerate(months)
    }
    totals = records.filter(between_dates(field, months[0].start, months[-1].end)).aggregate(
        **aggregates
    )
    for i, month in enumerate(months):
        value = Decimal(totals[f"count{i}"])
        yield MonthlyReading(month.start, value, _met(indicator, value))


def _manual(indicator, months):
    entries = indicator.values.filter(month__in=[m.start for m in months]).select_related(
        "recorded_by"
    )
    by_month = {entry.month: entry for entry in entries}
    for month in months:
        entry = by_month.get(month.start)
        value = entry.value if entry else None
        yield MonthlyReading(month.start, value, _met(indicator, value), manual=entry)


def readings(user, indicator, period, *, now) -> tuple[MonthlyReading, ...]:
    """Read a whole period in one snapshot, omitting months that have not begun."""
    with one_reading():
        indicator = visible_indicators(user).get(pk=indicator.pk)
        period = period_for(indicator, period.start)
        today = timezone.localdate(now, timezone.get_default_timezone())
        months = [Month.through(start, today) for start in period.months() if start <= today]
        if not months:
            return ()
        if indicator.measure == Measure.MANUAL:
            return tuple(_manual(indicator, months))
        if indicator.measure == Measure.NONCONFORMANCES:
            return tuple(_counts(staff_nonconformances(user), indicator, months))

        tickets = staff_requests(user).filter(category__is_restricted=False)
        if indicator.measure in PERCENTAGES:
            return tuple(_rates(tickets, indicator, months, now))
        if indicator.measure == Measure.PROBLEMS:
            tickets = tickets.filter(
                category__key__in=CATEGORY_KEYS, problem_reason_id=indicator.problem_reason_id
            )
        return tuple(_counts(tickets, indicator, months))
