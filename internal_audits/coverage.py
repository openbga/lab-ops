"""What an audit programme covers: for each item, the parts of the period its audits fall due in,
and the audits planned from it in each (docs/product.md "Audit programme").

An item with n audits in the period splits the period into n parts, one audit due in each: whole
months when the period starts on the first day of a month, ends on the last day of one and its
months divide into n equal parts, otherwise equal parts of its days (a period of fewer days than
n has one part per day). An audit planned from the item counts in the part holding the day it
started (in the laboratory's time zone), or, before it starts, its first planned day; an audit
counted outside the period is listed apart. A part is

- Audited when an audit counted in it has a signed report (Reported or Closed),
- In progress when one counted in it has started and none is reported,
- Overdue when its last day has passed and no audit counted in it has started,
- Planned when an audit planned in it has not started and its last day has not passed,
- Due when today falls in it and nothing is planned in it,
- Not yet due otherwise.

Only items an approval has included and that are not removed fall due. Every count reads the audits
and their findings as the page's one reading sees them; nothing is stored.
"""

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.db.models import Count, Q
from django.utils import timezone

from .models import AuditCoverage, AuditStatus, ProgrammeItem

AUDITED, IN_PROGRESS, OVERDUE, PLANNED, DUE, LATER = (
    "audited",
    "in_progress",
    "overdue",
    "planned",
    "due",
    "later",
)
STATE_LABELS = {
    AUDITED: "Audited",
    IN_PROGRESS: "In progress",
    OVERDUE: "Overdue",
    PLANNED: "Planned",
    DUE: "Due",
    LATER: "Not yet due",
}
REPORTED_STATUSES = (AuditStatus.REPORTED, AuditStatus.CLOSED)


def _add_months(day, months):
    """The first day of the month `months` after the month of `day` (day is a first day)."""
    total = day.year * 12 + (day.month - 1) + months
    return date(total // 12, total % 12 + 1, 1)


def _whole_months(first, last):
    """How many whole months the period covers, when it starts on the first day of a month and
    ends on the last day of one; 0 otherwise."""
    if first.day != 1 or last.day != monthrange(last.year, last.month)[1]:
        return 0
    return (last.year - first.year) * 12 + (last.month - first.month) + 1


def windows(first, last, count):
    """The parts of the period `first`..`last` (both included) in which `count` audits fall due,
    each as (first day, last day), in order."""
    days = (last - first).days + 1
    count = max(1, min(count, days))
    months = _whole_months(first, last)
    if months and months % count == 0:
        step = months // count
        starts = [_add_months(first, i * step) for i in range(count)]
    else:
        starts = [first + timedelta(days=(i * days) // count) for i in range(count)]
    # Each part ends the day before the next starts, and the last on the period's last day (never
    # a day past it, which the calendar may not have).
    ends = [start - timedelta(days=1) for start in starts[1:]] + [last]
    return list(zip(starts, ends, strict=True))


def counted_day(audit):
    """The day an audit counts on: the day it started in the laboratory's time zone, or its first
    planned day before it starts."""
    if audit.started_at is not None:
        return timezone.localdate(audit.started_at, timezone.get_default_timezone())
    return audit.planned_from


@dataclass
class Window:
    first: date
    last: date
    audits: list = field(default_factory=list)
    state: str = LATER

    @property
    def label(self):
        return STATE_LABELS[self.state]


def _state(window, today):
    statuses = {audit.status for audit in window.audits}
    if statuses & set(REPORTED_STATUSES):
        return AUDITED
    if AuditStatus.IN_PROGRESS in statuses:
        return IN_PROGRESS
    if window.last < today:
        return OVERDUE
    if AuditStatus.PLANNED in statuses:
        return PLANNED
    if window.first <= today:
        return DUE
    return LATER


@dataclass
class ItemCoverage:
    item: ProgrammeItem
    audits: list  # every audit planned from it now, oldest counted day first
    windows: list  # Window, for an approved item that is not removed; [] otherwise
    outside: list  # audits counted outside the period
    open_findings: int = 0
    overdue_findings: int = 0

    @property
    def falls_due(self):
        return bool(self.windows)

    @property
    def overdue(self):
        return sum(1 for window in self.windows if window.state == OVERDUE)

    @property
    def audited(self):
        return sum(1 for window in self.windows if window.state == AUDITED)


def programme_coverage(programme, today, audits):
    """The coverage of each of the programme's items (removed ones included, last), in number
    order. `audits` is the reader's queryset of audits (selectors.staff_audits), annotated here
    with their findings' counts."""
    from .selectors import with_finding_counts

    items = list(
        ProgrammeItem.objects.filter(programme=programme)
        .select_related("removed_by", "laboratory")
        .order_by("number")
    )
    rows = list(
        AuditCoverage.objects.filter(item__in=items, removed_at__isnull=True).values_list(
            "item_id", "audit_id"
        )
    )
    found = {
        audit.pk: audit
        for audit in with_finding_counts(
            audits.filter(pk__in={audit_id for _item, audit_id in rows}), today
        )
    }
    by_item = {}
    for item_id, audit_id in rows:
        if audit_id in found:
            by_item.setdefault(item_id, []).append(found[audit_id])
    result = []
    for item in items:
        planned = sorted(by_item.get(item.pk, []), key=lambda audit: (counted_day(audit), audit.pk))
        parts, outside = [], []
        due = item.removed_at is None and item.approved_in is not None
        if due:
            parts = [
                Window(first, last)
                for first, last in windows(
                    programme.period_from, programme.period_to, item.audits_due
                )
            ]
        for audit in planned:
            counted = counted_day(audit)
            if not programme.period_from <= counted <= programme.period_to:
                outside.append(audit)
                continue
            for window in parts:
                if window.first <= counted <= window.last:
                    window.audits.append(audit)
        for window in parts:
            window.state = _state(window, today)
        result.append(
            ItemCoverage(
                item=item,
                audits=planned,
                windows=parts,
                outside=outside,
                open_findings=sum(audit.open_finding_count for audit in planned),
                overdue_findings=sum(audit.overdue_finding_count for audit in planned),
            )
        )
    result.sort(key=lambda row: (row.item.removed_at is not None, row.item.number))
    return result


def item_counts(programme_ids):
    """For each programme id: its items that are not removed (live) and those an approval has
    included (approved), for the programme list."""
    counts = (
        ProgrammeItem.objects.filter(programme_id__in=programme_ids, removed_at__isnull=True)
        .values("programme_id")
        .annotate(live=Count("pk"), approved=Count("pk", filter=Q(approved_in__isnull=False)))
    )
    return {row["programme_id"]: row for row in counts}
