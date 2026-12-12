"""Counts of nonconformances for the summary page: records raised in each calendar month by
source, and by area, over the same months. Months are laboratory dates (settings.TIME_ZONE).
Counts only: no score, rate or target. The caller passes records it has authorized
(selectors.staff_nonconformances)."""

from collections import Counter
from datetime import date, datetime, time

from django.db.models import Count
from django.db.models.functions import Lower, Trim, TruncMonth
from django.utils import timezone

from locations.models import PerformingLaboratory
from locations.quality import WHOLE

from .models import Source

MONTHS = 12


def _month_start(day, back):
    """The first day of the month `back` months before `day`'s month."""
    index = day.year * 12 + day.month - 1 - back
    return date(index // 12, index % 12 + 1, 1)


def period(today=None, months=MONTHS):
    """(first day, list of month starts oldest first) of the last `months` months, this one
    included."""
    today = today or timezone.localdate()
    starts = [_month_start(today, back) for back in range(months - 1, -1, -1)]
    return starts[0], starts


def window(today=None, months=MONTHS):
    """(first day, month starts oldest first, since, until) of the last `months` months: `since`
    and `until` are the moments, in the laboratory's time zone, where the first month begins and
    where the month after this one begins. Every table of the summary page counts these months
    from the same `today`."""
    first, starts = period(today, months)
    zone = timezone.get_current_timezone()
    since = timezone.make_aware(datetime.combine(first, time.min), zone)
    until = timezone.make_aware(datetime.combine(_month_start(starts[-1], -1), time.min), zone)
    return first, starts, since, until


def month_of(moment):
    """The first day of the laboratory month `moment` (an aware datetime, or a date) falls in."""
    if isinstance(moment, datetime):
        moment = timezone.localtime(moment, timezone.get_current_timezone()).date()
    return moment.replace(day=1)


def counts(records, today=None, months=MONTHS):
    """{"months": [{"month", "by_source": [n per Source], "total"}] newest first,
    "sources": [(value, label)], "source_totals": [n per Source], "total",
    "areas": [{"area", "count"}] most first, "first": first day, "laboratories": counts by ID}."""
    first, starts, since, until = window(today, months)
    zone = timezone.get_current_timezone()
    # Count each record once, across all three breakdowns.
    rows = (
        records.filter(raised_at__gte=since, raised_at__lt=until)
        .annotate(
            month=TruncMonth("raised_at", tzinfo=zone),
            key=Lower(Trim("area")),
            label=Trim("area"),
        )
        .values("month", "source", "key", "label", "laboratory_id")
        .annotate(n=Count("pk"))
    )
    table, areas = {}, {}
    laboratories = Counter()
    for row in rows:
        laboratories[row["laboratory_id"]] += row["n"]
        month = (
            timezone.localtime(row["month"], zone).date()
            if isinstance(row["month"], datetime)
            else row["month"]
        )
        by_source = table.setdefault(month, {})
        by_source[row["source"]] = by_source.get(row["source"], 0) + row["n"]
        count, label = areas.get(row["key"], (0, row["label"] or ""))
        areas[row["key"]] = (count + row["n"], min(label, row["label"] or ""))
    sources = list(Source.choices)
    months_out = []
    for start in reversed(starts):
        by_source = [table.get(start, {}).get(value, 0) for value, _ in sources]
        months_out.append({"month": start, "by_source": by_source, "total": sum(by_source)})
    source_totals = [sum(m["by_source"][i] for m in months_out) for i in range(len(sources))]
    area_rows = sorted(areas.items(), key=lambda item: (-item[1][0], item[0] or ""))
    return {
        "first": first,
        "laboratories": laboratories,
        "months": months_out,
        "sources": sources,
        "source_totals": source_totals,
        "total": sum(source_totals),
        "areas": [{"area": label, "count": count} for _, (count, label) in area_rows],
    }


def laboratory_rows(counts, capas):
    """The same authorized twelve-month totals by the laboratory recorded today."""
    names = PerformingLaboratory.objects.values_list("pk", "name")
    return [
        {
            "label": name,
            "raised": counts["laboratories"][pk],
            "opened": capas["opened_by_laboratory"][pk],
            "closed": capas["closed_by_laboratory"][pk],
        }
        for pk, name in [(None, WHOLE), *names]
    ]
