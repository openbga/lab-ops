"""Review dates and named holds on the original records. No record copies or expiry task."""

import re
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from django.core.paginator import Page, Paginator
from django.db.models import CharField, Q, Value
from django.db.models.functions import Cast
from django.http import Http404
from django.utils import timezone

from . import catalog, services
from .models import ReviewPeriod


@dataclass(frozen=True)
class Item:
    source: catalog.Source
    record_id: str
    reference: str
    href: str | None
    retained_on: date | None
    due_on: date | None
    held: bool


@dataclass(frozen=True)
class Review:
    period: ReviewPeriod | None
    sources: list[catalog.Source]
    page: Page
    today: date
    category: str
    source: str
    mode: str
    q: str


def _shift_months(value, months, *, through_month_end=False):
    years, month = divmod(value.month - 1 + months, 12)
    year = value.year + years
    if year > date.max.year:
        return date.max
    if year < date.min.year:
        return date.min
    last = monthrange(year, month + 1)[1]
    return date(year, month + 1, last if through_month_end else min(value.day, last))


def _months(period):
    return period.amount * (12 if period.unit == "years" else 1)


def end_date(start, period):
    if not start or not period or not period.amount:
        return None
    if period.unit == "days":
        return start + min(timedelta(days=period.amount), date.max - start)
    return _shift_months(start, _months(period))


def _cutoff(today, period):
    """Latest start whose last retained day is strictly before today.

    If yesterday ended a month, all dates through the end of the starting month
    qualify. For instance, January 29–31 all reach one month on February 28 in
    a non-leap year. Filtering on the date keeps pagination in PostgreSQL.
    """
    yesterday = today - timedelta(days=1)
    if period.unit == "days":
        return yesterday - timedelta(days=period.amount)
    last = monthrange(yesterday.year, yesterday.month)[1]
    return _shift_months(yesterday, -_months(period), through_month_end=yesterday.day == last)


def _item(kind, record, period, held):
    return Item(
        source=kind,
        record_id=str(record.pk),
        reference=kind.reference(record),
        href=kind.href(record) if kind.href else None,
        retained_on=record.retained_on,
        due_on=end_date(record.retained_on, period),
        held=held,
    )


def item(actor, source, record_id):
    kind, record = catalog.target(actor, source, record_id)
    latest = services.hold_for(kind.key, str(record.pk))
    return _item(kind, record, services.period_for(kind.category), bool(latest and latest.held))


_REFERENCE_ID = re.compile(
    r"[ -]([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|[0-9]+)$", re.IGNORECASE
)


def _match(records, kind, text):
    # Narrow a generated reference such as "Ticket file 41" or "PT-000041" to
    # a single key per type. A match must also pass the full reference check.
    candidate = text.casefold()
    try:
        condition = Q(pk=catalog.primary_key(records.model, candidate))
    except Http404:
        condition = Q(pk__in=[])
        suffix = _REFERENCE_ID.search(candidate)
        if suffix and not kind.number_field:
            key = str(int(suffix[1])) if suffix[1].isdecimal() else suffix[1]
            try:
                condition = Q(pk=catalog.primary_key(records.model, key))
            except Http404:
                pass
    if kind.number_field:
        condition |= Q(**{f"{kind.number_field}__iexact": text})
    return records.filter(condition)


def _keys(actor, kind, mode, text, cutoff):
    records = kind.records(actor).order_by()
    if text:
        records = _match(records, kind, text)
    records = records.annotate(
        retention_type=Value(kind.key, output_field=CharField()),
        retention_id=Cast("pk", CharField()),
        retention_held=services.held_condition(kind.key),
    )
    if mode == "held":
        records = records.filter(retention_held=True)
    elif mode == "due":
        records = records.filter(retention_held=False, retained_on__lte=cutoff)
    return records.values_list("retained_on", "retention_type", "retention_id", "retention_held")


def _details(actor, selected, keys, period):
    # One authorized metadata query per type on this page, even for mixed results.
    # Omit a subject that is no longer visible when the link would be displayed.
    keys = list(keys)
    by_type = defaultdict(list)
    for _, source, pk, _ in keys:
        by_type[source].append(pk)
    details = {}
    for key, ids in by_type.items():
        for record in selected[key].records(actor).filter(pk__in=ids):
            details[key, str(record.pk)] = record
    return [
        _item(selected[key], details[key, pk], period, held)
        for _, key, pk, held in keys
        if (key, pk) in details
    ]


def review(
    actor,
    *,
    category="tickets",
    source="",
    mode="due",
    q="",
    page=1,
    per_page=25,
    sort="retained_on",
):
    actor, sources = catalog.authorized_sources(actor, category)
    selected = {kind.key: kind for kind in sources if not source or source == kind.key}
    if (source and not selected) or mode not in {"due", "held", "all"}:
        raise Http404
    if sort not in {"retained_on", "-retained_on"}:
        raise Http404
    q = q.strip()
    if len(q) > 200:
        raise Http404
    today = timezone.localdate(timezone=timezone.get_default_timezone())
    period = services.period_for(category)
    cutoff = _cutoff(today, period) if period and period.amount else None
    keys = []
    if selected and (mode != "due" or cutoff):
        queries = [_keys(actor, kind, mode, q, cutoff) for kind in selected.values()]
        combined = queries[0].union(*queries[1:], all=True) if len(queries) > 1 else queries[0]
        keys = combined.order_by(sort, "retention_type", "retention_id")
    if q:
        # A reference resolves to a bounded set of unique IDs, not a title or
        # content search. Verify the prefix before computing counts and pages.
        wanted = q.casefold()
        matches = [
            row
            for row in _details(actor, selected, keys, period)
            if wanted in {row.reference.casefold(), row.record_id.casefold()}
        ]
        result = Paginator(matches, per_page).get_page(page)
    else:
        result = Paginator(keys, per_page).get_page(page)
        result.object_list = _details(actor, selected, result.object_list, period)
    return Review(period, sources, result, today, category, source, mode, q)
