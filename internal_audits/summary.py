"""Counts of internal audits for the audit summary page, as a management review reads them
(docs/product.md "Audit summary"), over the last twelve laboratory months, this one included
(nonconformance.summary.period), in the laboratory's time zone (settings.TIME_ZONE) whatever zone
a caller has activated.

- Audits against the programme: each audit programme whose period has started by today and has
  not ended before the first of those months, with each item that falls due (an approval has
  included it and it is not removed) and its parts of the period by state, as the programme's own
  page shows them (coverage.programme_coverage), and the programme's totals. The parts count over
  the programme's whole period, not only the twelve months.
- Audits by month: audits started, reports signed, and of those reports, the audits planned from
  a programme's item and the audits planned from none. Coverage cannot change once a report is
  signed, so the split is the one the report signed.
- Findings: the findings of the reports signed in those months (withdrawn ones never reach a
  report), by class and by the areas of the programme items their audit is planned from, each
  area once per finding: how many, how many are closed and how many are open today. The findings
  of audits planned from no item are counted apart, not as an area.
- Responses past their date: every open finding, of any audit and whenever its report was signed,
  whose response date is before today, by class and by how many days have passed since.

A finding counts under its class as recorded, and an area as its item reads now; classes and
areas compare as trend rules compare areas (nonconformance.models.compared: compatibility form,
spaces collapsed, case folded), each shown with the least of its spellings, spaces collapsed.
Counts only: no score, rate or target. The caller passes what it has authorized
(selectors.staff_audits, staff_findings, staff_programmes)."""

from collections import Counter, defaultdict
from datetime import datetime, time

from django.db.models import Exists, OuterRef
from django.utils import timezone

from locations.models import PerformingLaboratory
from locations.quality import WHOLE
from nonconformance.models import compared
from nonconformance.summary import MONTHS, _month_start, period

from . import coverage
from .models import AuditCoverage

STATES = (
    coverage.AUDITED,
    coverage.IN_PROGRESS,
    coverage.OVERDUE,
    coverage.PLANNED,
    coverage.DUE,
    coverage.LATER,
)
MONTH_FIELDS = ("started", "reported", "from_programme", "not_from_programme")
FINDING_FIELDS = ("findings", "closed", "open")
# (key, label, fewest days past, most days past or None): how long ago a response date passed.
PAST_BANDS = (
    ("days_30", "1 to 30 days", 1, 30),
    ("days_90", "31 to 90 days", 31, 90),
    ("longer", "More than 90 days", 91, None),
)


def _zone():
    return timezone.get_default_timezone()


def window(today, months=MONTHS):
    """(first day, month starts oldest first, since, until): `since` and `until` are the moments,
    in the laboratory's time zone, where the first month begins and where the month after this one
    begins."""
    first, starts = period(today, months)
    zone = _zone()
    since = timezone.make_aware(datetime.combine(first, time.min), zone)
    until = timezone.make_aware(datetime.combine(_month_start(starts[-1], -1), time.min), zone)
    return first, starts, since, until


def month_of(moment):
    """The first day of the laboratory month an aware datetime falls in."""
    return timezone.localdate(moment, _zone()).replace(day=1)


def _label(text):
    """A class or area as shown: spaces collapsed."""
    return " ".join((text or "").split())


def _keyed(texts):
    """{key: label} of `texts`, each key (compared) with the least of its labels."""
    found = {}
    for text in texts:
        key, label = compared(text), _label(text)
        known = found.get(key)
        found[key] = label if known is None else min(known, label)
    return found


def _programmes(programmes, audits, today, first):
    """Each programme in the summary, newest period first: {"programme", "items": [{"item",
    "due": its parts, "by_state": parts in each of STATES}] in item number order, "totals": the
    same summed, "waiting": items not removed that no approval has included}."""
    result = []
    chosen = programmes.filter(period_from__lte=today, period_to__gte=first).order_by(
        "-period_from", "-pk"
    )
    for programme in chosen:
        rows = coverage.programme_coverage(programme, today, audits)
        items = []
        for row in rows:
            if not row.falls_due:
                continue
            states = Counter(window.state for window in row.windows)
            items.append(
                {
                    "item": row.item,
                    "due": len(row.windows),
                    "by_state": [states[state] for state in STATES],
                }
            )
        result.append(
            {
                "programme": programme,
                "items": items,
                "totals": {
                    "due": sum(item["due"] for item in items),
                    "by_state": [
                        sum(item["by_state"][index] for item in items)
                        for index in range(len(STATES))
                    ],
                },
                "waiting": sum(
                    1 for row in rows if row.item.removed_at is None and not row.falls_due
                ),
            }
        )
    return result


def _months(audits, starts, since, until, laboratories):
    """[{"month", *MONTH_FIELDS}] newest first."""
    table = {start: dict.fromkeys(MONTH_FIELDS, 0) for start in starts}
    for started_at, laboratory_id in audits.filter(
        started_at__gte=since, started_at__lt=until
    ).values_list("started_at", "laboratory_id"):
        table[month_of(started_at)]["started"] += 1
        laboratories[laboratory_id]["started"] += 1
    planned = AuditCoverage.objects.filter(audit=OuterRef("pk"), removed_at__isnull=True)
    reported = (
        audits.filter(reported_at__gte=since, reported_at__lt=until)
        .annotate(from_programme=Exists(planned))
        .values_list("reported_at", "from_programme", "laboratory_id")
    )
    for reported_at, from_programme, laboratory_id in reported:
        laboratories[laboratory_id]["reported"] += 1
        row = table[month_of(reported_at)]
        row["reported"] += 1
        row["from_programme" if from_programme else "not_from_programme"] += 1
    return [{"month": start, **table[start]} for start in reversed(starts)]


def _areas(audit_ids):
    """{audit id: {area key: label}} of the areas of the programme items each audit is planned
    from now ({} for an audit planned from none)."""
    rows = AuditCoverage.objects.filter(
        audit_id__in=audit_ids, removed_at__isnull=True
    ).values_list("audit_id", "item__area")
    found = {pk: [] for pk in audit_ids}
    for audit_id, area in rows:
        found[audit_id].append(area)
    return {pk: _keyed(areas) for pk, areas in found.items()}


def _table(entries):
    """Rows of {"key", "label", *FINDING_FIELDS} from {key: row}, most findings first, then by
    key."""
    return sorted(entries.values(), key=lambda row: (-row["findings"], row["key"]))


def _findings(findings, audits, since, until, laboratories):
    """(by class, by area, of audits planned from no item, totals) of the findings of the reports
    signed in [since, until)."""
    rows = list(
        findings.filter(
            audit__in=audits,
            audit__reported_at__gte=since,
            audit__reported_at__lt=until,
            withdrawn_at__isnull=True,
        ).values_list("audit_id", "finding_class", "closed_at", "audit__laboratory_id")
    )
    areas_of = _areas({row[0] for row in rows})
    classes, areas = {}, {}
    zero = dict.fromkeys(FINDING_FIELDS, 0)
    totals, unplanned = dict(zero), dict(zero)

    def count(entry, closed_at):
        entry["findings"] += 1
        entry["closed" if closed_at is not None else "open"] += 1

    for audit_id, finding_class, closed_at, laboratory_id in rows:
        laboratories[laboratory_id]["findings"] += 1
        key, label = compared(finding_class), _label(finding_class)
        entry = classes.setdefault(key, {"key": key, "label": label, **zero})
        entry["label"] = min(entry["label"], label)
        count(entry, closed_at)
        count(totals, closed_at)
        if not areas_of[audit_id]:
            count(unplanned, closed_at)
        for area_key, area_label in areas_of[audit_id].items():
            entry = areas.setdefault(area_key, {"key": area_key, "label": area_label, **zero})
            entry["label"] = min(entry["label"], area_label)
            count(entry, closed_at)
    return _table(classes), _table(areas), unplanned, totals


def band_of(days):
    """The PAST_BANDS key for a response date `days` days before today (days >= 1)."""
    for key, _label, fewest, most in PAST_BANDS:
        if days >= fewest and (most is None or days <= most):
            return key
    raise ValueError(days)


def _past(findings, audits, today, laboratories):
    """(rows by class [{"key", "label", "total", *band keys, "by_band": the bands' counts in
    PAST_BANDS order}] most first, totals: the same over every class) of open findings whose
    response date is before today."""
    from .selectors import overdue_findings

    rows = overdue_findings(findings.filter(audit__in=audits), today).values_list(
        "finding_class", "respond_by", "audit__laboratory_id"
    )
    bands = [key for key, *_rest in PAST_BANDS]
    empty = {"total": 0, **dict.fromkeys(bands, 0)}
    classes, totals = {}, dict(empty)
    for finding_class, respond_by, laboratory_id in rows:
        laboratories[laboratory_id]["past"] += 1
        key, label = compared(finding_class), _label(finding_class)
        band = band_of((today - respond_by).days)
        entry = classes.setdefault(key, {"key": key, "label": label, **empty})
        entry["label"] = min(entry["label"], label)
        for target in (entry, totals):
            target["total"] += 1
            target[band] += 1
    ordered = sorted(classes.values(), key=lambda row: (-row["total"], row["key"]))
    for row in (*ordered, totals):
        row["by_band"] = [row[band] for band in bands]
    return ordered, totals


def _laboratories(laboratories, programmes):
    """Count each part against its item and each start, report or finding against its audit."""
    for programme in programmes:
        for row in programme["items"]:
            laboratories[row["item"].laboratory_id]["due"] += row["due"]
    names = [
        (None, WHOLE),
        *PerformingLaboratory.objects.values_list("pk", "name"),
    ]
    return [
        {
            "laboratory_id": pk,
            "label": name,
            **{
                field: laboratories[pk][field]
                for field in ("due", "started", "reported", "findings", "past")
            },
        }
        for pk, name in names
    ]


def counts(*, audits, findings, programmes, today, months=MONTHS):
    """The tables of the audit summary page:
    {"first": first day, "today",
     "programmes": [{"programme", "items", "totals", "waiting"}] (see _programmes),
     "months": [{"month", *MONTH_FIELDS}] newest first, "month_totals": the same over the months,
     "months_counted": whether any audit started or any report was signed in them,
     "classes": [{"key", "label", *FINDING_FIELDS}], "areas": the same by area, "unplanned":
     {*FINDING_FIELDS} of the findings of audits planned from no programme item, "finding_totals":
     {*FINDING_FIELDS},
     "past": [{"key", "label", "total", *band keys, "by_band"}] by class, "past_totals"}."""
    first, starts, since, until = window(today, months)
    laboratories = defaultdict(Counter)
    month_rows = _months(audits, starts, since, until, laboratories)
    classes, areas, unplanned, finding_totals = _findings(
        findings, audits, since, until, laboratories
    )
    past, past_totals = _past(findings, audits, today, laboratories)
    programme_rows = _programmes(programmes, audits, today, first)
    month_totals = {name: sum(row[name] for row in month_rows) for name in MONTH_FIELDS}
    return {
        "first": first,
        "today": today,
        "programmes": programme_rows,
        "laboratories": _laboratories(laboratories, programme_rows),
        "months": month_rows,
        "month_totals": month_totals,
        "months_counted": bool(month_totals["started"] or month_totals["reported"]),
        "classes": classes,
        "areas": areas,
        "unplanned": unplanned,
        "finding_totals": finding_totals,
        "past": past,
        "past_totals": past_totals,
    }
