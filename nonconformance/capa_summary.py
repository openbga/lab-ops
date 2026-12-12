"""Counts of CAPAs for the quality summary page, as a management review reads them, over the same
twelve laboratory months as summary.counts:

- by month: CAPAs opened, signed closings, the days each closing took from the day the CAPA was
  opened (median and longest), and effectiveness checks recorded, effective or not;
- by what each CAPA was opened for, and by the areas of the nonconformances linked to it, CAPAs
  opened and closings over the twelve months;
- the actions of approved plans by the month they fall due: done on or before the due date, done
  after it, open past it (overdue) or not yet due, and how many had more time granted;
- requests for more time by the month they were asked, by their decision.

A closing is a signed closing (CapaClosing), timed by its sign-off; a CAPA reopened and closed
again counts each closing, and the days of a later closing run from the day it was opened. A CAPA
closed before closings were signed (migration 0006) has no closing row and counts once, at its
closed_at, while it stays closed. Actions are counted as they stand today: their due date in force
(after any extension granted) and when they were last marked done; an action waiting for a plan's
approval, or removed from the plan, is not counted. Areas compare as summary.counts compares them
(letter case and surrounding spaces ignored). Counts only: no score, rate or target. The caller
passes the CAPAs it has authorized (capa_selectors.staff_capas)."""

from collections import Counter
from decimal import Decimal

from django.db.models import Exists, OuterRef, Subquery
from django.db.models.functions import Lower, Trim
from django.utils import timezone

from core.models import SignOff

from .models import (
    CapaAction,
    CapaActionExtension,
    CapaActionState,
    CapaCheck,
    CapaClosing,
    CapaEffectiveness,
    CapaLink,
    CapaOrigin,
    CapaStatus,
    ExtensionState,
)
from .summary import MONTHS, _month_start, month_of, window

# Actions of an approved plan: to be done, or done (verified or not).
COUNTED_ACTIONS = (CapaActionState.OPEN, CapaActionState.DONE, CapaActionState.VERIFIED)
ACTION_FIELDS = ("due", "on_time", "late", "overdue", "not_yet_due", "extended")
EXTENSION_FIELDS = ("asked", "granted", "refused", "lapsed", "waiting")
EXTENSION_STATES = {
    ExtensionState.GRANTED: "granted",
    ExtensionState.REFUSED: "refused",
    ExtensionState.LAPSED: "lapsed",
    ExtensionState.ASKED: "waiting",
}


def median(values):
    """The median of whole numbers as a Decimal (a half where the middle falls between two), or
    None when there are none."""
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return Decimal(ordered[middle])
    return Decimal(ordered[middle - 1] + ordered[middle]) / 2


def _days(opened_at, closed_at):
    """Laboratory days from the day a CAPA was opened to the day of a closing."""
    return (timezone.localdate(closed_at) - timezone.localdate(opened_at)).days


def _closings(capas, since, until):
    """(capa id, origin, opened at, closed at, laboratory id) of each closing in [since, until)."""
    signed_at = SignOff.objects.filter(pk=OuterRef("sign_off_id")).values("signed_at")[:1]
    signed = (
        CapaClosing.objects.filter(capa__in=capas)
        .annotate(at=Subquery(signed_at))
        .filter(at__gte=since, at__lt=until)
        .values_list("capa_id", "capa__origin", "capa__raised_at", "at", "capa__laboratory_id")
    )
    unsigned = (
        capas.filter(status=CapaStatus.CLOSED, closed_at__gte=since, closed_at__lt=until)
        .exclude(Exists(CapaClosing.objects.filter(capa=OuterRef("pk"))))
        .values_list("pk", "origin", "raised_at", "closed_at", "laboratory_id")
    )
    return [*signed, *unsigned]


def _areas(capa_ids):
    """{capa id: {area key: label}} of the areas of the nonconformances linked to each CAPA now
    (key "" for a CAPA with none, label "")."""
    rows = (
        CapaLink.objects.filter(capa_id__in=capa_ids, removed_at__isnull=True)
        .annotate(key=Lower(Trim("nonconformance__area")), label=Trim("nonconformance__area"))
        .values_list("capa_id", "key", "label")
    )
    areas = {pk: {} for pk in capa_ids}
    for pk, key, label in rows:
        if not key:
            continue
        known = areas[pk].get(key)
        areas[pk][key] = label if known is None else min(known, label)
    for found in areas.values():
        if not found:
            found[""] = ""
    return areas


def _actions(capas, starts, today):
    """{month start: {field: n}} of the actions due in each month, as they stand today."""
    granted = CapaActionExtension.objects.filter(
        action=OuterRef("pk"), state=ExtensionState.GRANTED
    )
    rows = (
        CapaAction.objects.filter(capa__in=capas, state__in=COUNTED_ACTIONS)
        .filter(due_on__gte=starts[0], due_on__lt=_month_start(starts[-1], -1))
        .annotate(extended=Exists(granted))
        .values_list("due_on", "state", "finished_at", "extended")
    )
    table = {start: dict.fromkeys(ACTION_FIELDS, 0) for start in starts}
    for due_on, state, finished_at, extended in rows:
        counts = table[month_of(due_on)]
        counts["due"] += 1
        if state == CapaActionState.OPEN:
            counts["overdue" if due_on < today else "not_yet_due"] += 1
        else:
            counts["on_time" if timezone.localdate(finished_at) <= due_on else "late"] += 1
        counts["extended"] += bool(extended)
    return table


def _extensions(capas, since, until, starts):
    """{month start: {field: n}} of the requests for more time asked in each month."""
    rows = CapaActionExtension.objects.filter(
        action__capa__in=capas, asked_at__gte=since, asked_at__lt=until
    ).values_list("asked_at", "state")
    table = {start: dict.fromkeys(EXTENSION_FIELDS, 0) for start in starts}
    for asked_at, state in rows:
        counts = table[month_of(asked_at)]
        counts["asked"] += 1
        counts[EXTENSION_STATES[state]] += 1
    return table


def _totals(rows, fields):
    return {field: sum(row[field] for row in rows) for field in fields}


def counts(capas, today=None, months=MONTHS):
    """The CAPA tables of the summary page, each month list newest first:
    {"first": first day, "counted": whether anything was opened, closed or checked,
     "opened_or_closed": whether anything was opened or closed,
     "months": [{"month", "opened", "closed", "median_days", "longest_days", "effective",
                 "not_effective"}], "totals": the same over the twelve months,
     "sources": [{"value", "label", "opened", "closed"}] in CapaOrigin order,
     "areas": [{"area", "opened", "closed"}] most opened first, then most closed ("" = no area
               recorded: no nonconformance linked, or none with an area),
     "actions": {"months": [{"month", *ACTION_FIELDS}], "totals"},
     "extensions": {"months": [{"month", *EXTENSION_FIELDS}], "totals"}}."""
    today = today or timezone.localdate()
    first, starts, since, until = window(today, months)

    opened = list(
        capas.filter(raised_at__gte=since, raised_at__lt=until).values_list(
            "pk", "origin", "raised_at", "laboratory_id"
        )
    )
    closings = _closings(capas, since, until)
    checks = CapaCheck.objects.filter(
        capa__in=capas, checked_at__gte=since, checked_at__lt=until
    ).values_list("checked_at", "result")

    by_month = {
        start: {"opened": 0, "days": [], "effective": 0, "not_effective": 0} for start in starts
    }
    opened_by_laboratory, closed_by_laboratory = Counter(), Counter()
    for _pk, _origin, raised_at, laboratory_id in opened:
        opened_by_laboratory[laboratory_id] += 1
        by_month[month_of(raised_at)]["opened"] += 1
    for _pk, _origin, raised_at, closed_at, laboratory_id in closings:
        closed_by_laboratory[laboratory_id] += 1
        by_month[month_of(closed_at)]["days"].append(_days(raised_at, closed_at))
    for checked_at, result in checks:
        key = "effective" if result == CapaEffectiveness.EFFECTIVE else "not_effective"
        by_month[month_of(checked_at)][key] += 1

    def month_row(row, **extra):
        return {
            **extra,
            "opened": row["opened"],
            "closed": len(row["days"]),
            "median_days": median(row["days"]),
            "longest_days": max(row["days"], default=None),
            "effective": row["effective"],
            "not_effective": row["not_effective"],
        }

    months_out = [month_row(by_month[start], month=start) for start in reversed(starts)]
    every_day = [days for row in by_month.values() for days in row["days"]]
    totals = month_row(
        {
            "opened": len(opened),
            "days": every_day,
            "effective": sum(row["effective"] for row in by_month.values()),
            "not_effective": sum(row["not_effective"] for row in by_month.values()),
        }
    )

    sources = {value: {"opened": 0, "closed": 0} for value in CapaOrigin.values}
    for _pk, origin, _raised_at, _laboratory_id in opened:
        sources[origin]["opened"] += 1
    for _pk, origin, _raised_at, _closed_at, _laboratory_id in closings:
        sources[origin]["closed"] += 1

    areas_of = _areas({row[0] for row in opened} | {row[0] for row in closings})
    areas = {}
    for field, rows in (("opened", opened), ("closed", closings)):
        for row in rows:
            for key, label in areas_of[row[0]].items():
                entry = areas.setdefault(key, {"area": label, "opened": 0, "closed": 0})
                entry["area"] = min(entry["area"], label) if key else ""
                entry[field] += 1
    area_rows = sorted(
        areas.items(), key=lambda item: (-item[1]["opened"], -item[1]["closed"], item[0])
    )

    actions = _actions(capas, starts, today)
    extensions = _extensions(capas, since, until, starts)
    action_months = [{"month": start, **actions[start]} for start in reversed(starts)]
    extension_months = [{"month": start, **extensions[start]} for start in reversed(starts)]
    return {
        "first": first,
        "opened_by_laboratory": opened_by_laboratory,
        "closed_by_laboratory": closed_by_laboratory,
        # Whether the month table has anything to show, and the source and area tables (which
        # count CAPAs opened and closings only).
        "counted": bool(opened or closings or totals["effective"] or totals["not_effective"]),
        "opened_or_closed": bool(opened or closings),
        "months": months_out,
        "totals": totals,
        "sources": [
            {"value": value, "label": label, **sources[value]}
            for value, label in CapaOrigin.choices
        ],
        "areas": [entry for _key, entry in area_rows],
        "actions": {"months": action_months, "totals": _totals(action_months, ACTION_FIELDS)},
        "extensions": {
            "months": extension_months,
            "totals": _totals(extension_months, EXTENSION_FIELDS),
        },
    }
