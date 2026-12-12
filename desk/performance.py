"""Desk oversight measures and their ticket filters. Each measure groups one scoped query by
laboratory week. The four-week comparisons sum counts, so a quiet week has its proper weight."""

import logging
from datetime import timedelta
from decimal import Decimal

from django import forms
from django.db.models import Count, Exists, F, OuterRef, Q
from django.db.models.functions import TruncWeek
from django.utils import timezone

from core import dashboards

from .date_filters import between_dates
from .models import EntryKind, RequestEntry, Status

logger = logging.getLogger(__name__)
RESULTS = [("", "Any"), ("met", "Met"), ("missed", "Missed"), ("clock", "Has a clock")]
PERFORMANCE_DATES = ("response_due", "resolved", "reopened")


def _date(label):
    return forms.DateField(
        required=False, label=label, widget=forms.DateInput(attrs={"type": "date"})
    )


class PerformanceFilter(forms.Form):
    first_response = forms.ChoiceField(required=False, choices=RESULTS, label="First response")
    response_due_from = _date("First response due from")
    response_due_to = _date("First response due to")
    resolution = forms.ChoiceField(
        required=False, choices=[*RESULTS, ("events", "All resolution events")], label="Resolution"
    )
    resolved_from = _date("Resolved from")
    resolved_to = _date("Resolved to")
    reopened_from = _date("Reopened from")
    reopened_to = _date("Reopened to")


PERFORMANCE_FIELDS = tuple(PerformanceFilter.base_fields)
TARGET = Q(clock__target__isnull=False)
REOPENED = Q(
    event_data__old=Status.RESOLVED,
    event_data__new__in=[Status.OPEN, Status.WAITING_CLIENT, Status.WAITING_THIRD_PARTY],
)
# An unresolved duplicate resolves and closes in one change. A ticket already
# resolved keeps its original resolution date and event.
RESOLVED = Q(event_data__new=Status.RESOLVED) | (
    Q(event_data__duplicate=True, event_data__new=Status.CLOSED)
    & ~Q(event_data__old=Status.RESOLVED)
)


def response_result(result, now):
    """Desk target results. An unanswered ticket misses only after its deadline."""
    base = TARGET & Q(clock__first_response_due_at__isnull=False)
    due = F("clock__first_response_due_at")
    if result == "met":
        return base & Q(clock__first_response_met_at__lte=due)
    if result == "missed":
        return base & (
            Q(clock__first_response_met_at__gt=due)
            | Q(clock__first_response_met_at__isnull=True, clock__first_response_due_at__lt=now)
        )
    return base


def resolution_result(result):
    """Latest completed resolution, including a closed ticket. A reopening clears resolved_at."""
    base = TARGET & Q(clock__resolution_due_at__isnull=False, resolved_at__isnull=False)
    due = F("clock__resolution_due_at")
    if result == "met":
        return base & Q(resolved_at__lte=due)
    if result == "missed":
        return base & Q(resolved_at__gt=due)
    return base


def _changes(start, end):
    return RequestEntry.objects.filter(
        between_dates("created_at", start, end), kind=EntryKind.EVENT, event_action="status_changed"
    )


def filter_performance(queryset, cleaned, now=None):
    """Refine a ticket list. Exists keeps the row unique even after several reopenings."""
    if result := cleaned.get("first_response"):
        queryset = queryset.filter(response_result(result, now or timezone.now()))
    if cleaned.get("response_due_from") or cleaned.get("response_due_to"):
        queryset = queryset.filter(
            between_dates(
                "clock__first_response_due_at",
                cleaned.get("response_due_from"),
                cleaned.get("response_due_to"),
            ),
            clock__first_response_due_at__isnull=False,
        )
    result = cleaned.get("resolution")
    start, end = cleaned.get("resolved_from"), cleaned.get("resolved_to")
    if result == "events":
        events = _changes(start, end).filter(RESOLVED, request_id=OuterRef("pk"))
        queryset = queryset.filter(TARGET, Exists(events))
    else:
        if result:
            queryset = queryset.filter(resolution_result(result))
        if start or end:
            queryset = queryset.filter(
                between_dates("resolved_at", start, end), resolved_at__isnull=False
            )
    start, end = cleaned.get("reopened_from"), cleaned.get("reopened_to")
    if start or end:
        events = _changes(start, end).filter(REOPENED, request_id=OuterRef("pk"))
        queryset = queryset.filter(TARGET, Exists(events))
    return queryset


def _weekly(tickets, key, start, end, now):
    if key == "reopened":
        rows = _changes(start, end).filter(REOPENED | RESOLVED, request__in=tickets.filter(TARGET))
        stamp, numerator, denominator = "created_at", REOPENED, RESOLVED
    else:
        if key == "first_response":
            stamp = "clock__first_response_due_at"
            rows = tickets.filter(response_result("clock", now))
            numerator = response_result("met", now)
        else:
            stamp = "resolved_at"
            rows = tickets.filter(resolution_result("clock"))
            numerator = resolution_result("met")
        rows = rows.filter(between_dates(stamp, start, end))
        denominator = None
    totals = (
        rows.order_by()
        .values(week=TruncWeek(stamp, tzinfo=timezone.get_default_timezone()))
        .annotate(top=Count("pk", filter=numerator), total=Count("pk", filter=denominator))
    )
    return {row["week"].date(): (row["top"], row["total"]) for row in totals}


def _figure(key, weeks, counts, label=""):
    start, end = weeks[0], weeks[-1] + timedelta(days=6)
    top = sum(counts.get(day, (0, 0))[0] for day in weeks)
    total = sum(counts.get(day, (0, 0))[1] for day in weeks)

    def link(prefix, **extra):
        return dashboards.list_url(
            "desk:request-list",
            {
                "view": "all",
                "oversight": "yes",
                "unrestricted": "yes",
                f"{prefix}_from": start,
                f"{prefix}_to": end,
                **extra,
            },
        )

    if key == "reopened":
        links = (link("reopened"), link("resolved", resolution="events"))
    else:
        prefix = "response_due" if key == "first_response" else "resolved"
        links = tuple(link(prefix, **{key: state}) for state in ("met", "clock", "missed"))
    return {
        "start": start,
        "end": end,
        "label": label,
        "top": top,
        "top_url": links[0],
        "total": total,
        "total_url": links[1],
        "missed": total - top if key != "reopened" else None,
        "missed_url": links[2] if key != "reopened" else None,
        "share": Decimal(100 * top) / total if total else None,
    }


MEASURES = (
    ("first_response", "First response on time"),
    ("resolution", "Resolution on time"),
    ("reopened", "Reopened"),
)


def performance(tickets, now):
    """Read through the caller's authorized team scope, never through emergency access."""
    today = timezone.localdate(now, timezone.get_default_timezone())
    monday = today - timedelta(days=today.weekday())
    weeks = [monday - timedelta(weeks=i) for i in range(8, 0, -1)]
    tickets = tickets.filter(category__is_restricted=False)
    results = []
    for key, title in MEASURES:
        measure = {"key": key, "title": title}
        try:
            with dashboards._on_its_own():
                counts = _weekly(tickets, key, weeks[0], monday - timedelta(days=1), now)
                measure["figures"] = [
                    _figure(key, weeks[4:], counts, "Last four weeks"),
                    _figure(key, weeks[:4], counts, "Previous four weeks"),
                    *(_figure(key, [day], counts) for day in weeks),
                ]
        except Exception as exc:
            logger.warning(
                "Dashboard measure %s could not be counted (%s)", key, type(exc).__name__
            )
        results.append(measure)
    return tuple(results)
