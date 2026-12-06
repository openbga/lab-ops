# ruff: noqa: F811
"""The audit summary's counts (internal_audits.summary): which programmes are chosen and their
parts by state, audits by laboratory month, findings by class and by area, and responses past
their date. Synthetic data only; the laboratory's zone is America/New_York."""

from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.utils import timezone

from internal_audits import coverage, summary
from internal_audits.models import (
    Audit,
    AuditCoverage,
    AuditStatus,
    Finding,
    Programme,
    ProgrammeItem,
)
from internal_audits.tests.test_programme_services import (  # noqa: F401  (fixtures and helpers)
    add,
    approve,
    programme,
    remove,
    write,
)

pytestmark = pytest.mark.django_db

D = date
TODAY = D(2027, 6, 15)  # the twelve months run from 2026-07-01 to 2027-06-30
FIRST = D(2026, 7, 1)
NY = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def lab_zone(settings):
    settings.TIME_ZONE = "America/New_York"
    with timezone.override(NY):
        yield


def utc(*parts):
    return datetime(*parts, tzinfo=UTC)


def count(today=TODAY):
    return summary.counts(
        audits=Audit.objects.all(),
        findings=Finding.objects.all(),
        programmes=Programme.objects.all(),
        today=today,
    )


def plan(make_audit, items=(), day=None, **extra):
    day = day or D(2027, 3, 1)
    return make_audit(
        items=list(items), planned_from=day, planned_to=day + timedelta(days=2), **extra
    )


@contextmanager
def unguarded(table, trigger):
    """Without a database trigger that wants a real signature or an audit still in progress: the
    counts read what is stored, however it came to be."""
    guard = f"ALTER TABLE {table} {{}} TRIGGER {trigger}"
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")  # deferred checks run before the ALTER
        cursor.execute(guard.format("DISABLE"))
        try:
            yield
        finally:
            cursor.execute(guard.format("ENABLE"))


def stamp(audit, started=None, reported=None, summary="Synthetic summary."):
    """Put the audit in the state a start and a signed report leave it in, at those moments."""
    status = (
        AuditStatus.REPORTED
        if reported
        else AuditStatus.IN_PROGRESS
        if started
        else AuditStatus.PLANNED
    )
    with unguarded("internal_audits_audit", "internal_audit_signs_examined"):
        update_audit(audit, status, started, reported, summary)
    return Audit.objects.get(pk=audit.pk)


def update_audit(audit, status, started, reported, summary):
    Audit.objects.filter(pk=audit.pk).update(
        status=status,
        started_at=started,
        started_by=audit.created_by if started else None,
        reported_at=reported,
        report_sign_off_id=10_000 + audit.pk if reported else None,
        summary=summary if reported else "",
    )


def find(
    audit,
    sup,
    finding_class="Correction",
    *,
    closed=False,
    respond_by=None,
    withdrawn=False,
    statement="Synthetic statement.",
    requirement="SOP-TEST-001",
    evidence="Synthetic evidence.",
):
    number = Finding.objects.filter(audit=audit).count() + 1
    moment = utc(2027, 5, 1, 12)
    with unguarded("internal_audits_finding", "internal_audit_finding_insert"):
        return Finding.objects.create(
            audit=audit,
            number=number,
            statement=statement,
            finding_class=finding_class,
            needs_action=respond_by is not None,
            requirement=requirement,
            evidence=evidence,
            respond_by=respond_by,
            recorded_by=sup,
            closed_at=moment if closed else None,
            closed_by=sup if closed else None,
            closure_note="Synthetic closure." if closed else "",
            withdrawn_at=moment if withdrawn else None,
            withdrawn_by=sup if withdrawn else None,
            withdrawal_reason="Synthetic reason." if withdrawn else "",
        )


def reported_audit(make_audit, items=(), reported=None, **extra):
    """An audit planned from `items`, started a day before it reported."""
    summary = extra.pop("summary", "Synthetic summary.")
    reported = reported or utc(2027, 5, 10, 16)
    audit = plan(make_audit, items, **extra)
    return stamp(audit, started=reported - timedelta(days=1), reported=reported, summary=summary)


def drop_coverage(audit):
    """The audit is no longer planned from any item."""
    with unguarded("internal_audits_auditcoverage", "internal_audit_coverage_guard"):
        AuditCoverage.objects.filter(audit=audit).update(
            removed_at=utc(2027, 5, 11, 12), removed_by=audit.created_by
        )


def entry(programmes, programme):
    return next(row for row in programmes if row["programme"].pk == programme.pk)


@pytest.fixture
def quarterly(programme, aud, sup):
    """Item 1 "Receiving": four audits in 2027; item 2 "Reporting": one; both approved."""
    first = add(programme, aud, area="Receiving", audits_due=4)
    second = add(programme, aud, area="Reporting", audits_due=1)
    approve(programme, sup)
    return first, second


# ------------------------------------------------------------------------------ programmes


def test_programmes_overlapping_the_twelve_months_up_to_today_are_chosen(modules_on, aud):
    inside = write(aud, title="Inside", period_from=D(2027, 1, 1), period_to=D(2027, 12, 31))
    ended_on_first = write(
        aud, title="Ended on the first", period_from=D(2026, 6, 1), period_to=FIRST
    )
    started_today = write(aud, title="Starts today", period_from=TODAY, period_to=D(2028, 6, 14))
    too_old = write(aud, title="Too old", period_from=D(2026, 1, 1), period_to=D(2026, 6, 30))
    not_yet = write(
        aud, title="Not yet", period_from=TODAY + timedelta(days=1), period_to=D(2028, 6, 1)
    )
    chosen = [row["programme"] for row in count()["programmes"]]
    assert set(chosen) == {inside, ended_on_first, started_today}
    assert too_old not in chosen and not_yet not in chosen


def test_programmes_come_newest_period_first(modules_on, aud):
    older = write(aud, period_from=D(2026, 3, 1), period_to=D(2026, 12, 31))
    newer = write(aud, period_from=D(2027, 2, 1), period_to=D(2027, 12, 31))
    middle = write(aud, period_from=D(2026, 9, 1), period_to=D(2027, 8, 31))
    assert [row["programme"] for row in count()["programmes"]] == [newer, middle, older]


def test_no_programme_gives_none(modules_on):
    assert count()["programmes"] == []


def test_only_items_that_fall_due_are_listed_and_waiting_ones_are_counted(
    programme, quarterly, aud, sup
):
    first, second = quarterly
    add(programme, aud, area="Waiting one", audits_due=1)
    add(programme, aud, area="Waiting two", audits_due=1)
    remove(programme, aud, second)  # approved, then removed: neither listed nor waiting
    row = entry(count()["programmes"], programme)
    assert [part["item"].pk for part in row["items"]] == [first.pk]
    assert row["waiting"] == 2
    assert row["totals"]["due"] == 4


def test_an_item_removed_before_an_approval_is_not_waiting(programme, aud):
    gone = add(programme, aud, area="Dropped")
    remove(programme, aud, gone)
    row = entry(count()["programmes"], programme)
    assert row["items"] == [] and row["waiting"] == 0 and row["totals"]["due"] == 0


def test_parts_by_state_follow_the_programme_page_and_totals_add_up(
    programme, quarterly, make_audit, aud, sup
):
    first, second = quarterly
    # Receiving, quarters: audited (reported in Q1), due (today is in Q2), planned (Q3), not yet.
    reported = plan(make_audit, [first], D(2027, 2, 1))
    stamp(reported, started=utc(2027, 2, 2, 15), reported=utc(2027, 2, 5, 15))
    plan(make_audit, [first], D(2027, 8, 10))
    # Reporting, one part for the year: in progress.
    running = plan(make_audit, [second], D(2027, 3, 1))
    stamp(running, started=utc(2027, 3, 2, 15))

    row = entry(count()["programmes"], programme)
    by_item = {part["item"].pk: part for part in row["items"]}
    assert summary.STATES == (
        coverage.AUDITED,
        coverage.IN_PROGRESS,
        coverage.OVERDUE,
        coverage.PLANNED,
        coverage.DUE,
        coverage.LATER,
    )
    assert by_item[first.pk]["due"] == 4 and by_item[first.pk]["by_state"] == [1, 0, 0, 1, 1, 1]
    assert by_item[second.pk]["due"] == 1 and by_item[second.pk]["by_state"] == [0, 1, 0, 0, 0, 0]
    assert row["totals"] == {"due": 5, "by_state": [1, 1, 0, 1, 1, 1]}

    expected = {
        covered.item.pk: [
            sum(1 for window in covered.windows if window.state == state)
            for state in summary.STATES
        ]
        for covered in coverage.programme_coverage(programme, TODAY, Audit.objects.all())
        if covered.falls_due
    }
    assert {pk: part["by_state"] for pk, part in by_item.items()} == expected


def test_parts_count_over_the_whole_period_not_only_the_twelve_months(modules_on, aud, sup):
    long = write(aud, period_from=D(2025, 1, 1), period_to=D(2027, 12, 31))
    add(long, aud, area="Receiving", audits_due=3)  # years of 12 months each
    approve(long, sup)
    row = entry(count()["programmes"], long)
    assert row["items"][0]["due"] == 3
    assert row["items"][0]["by_state"] == [
        0,
        0,
        2,
        0,
        1,
        0,
    ]  # 2025 and 2026 overdue, 2027 holds today


def test_a_programme_without_a_due_item_has_zero_totals(programme):
    row = entry(count()["programmes"], programme)
    assert row["items"] == []
    assert row["totals"] == {"due": 0, "by_state": [0] * 6}


# ------------------------------------------------------------------------------ audits by month


def test_twelve_months_newest_first(modules_on):
    months = [row["month"] for row in count()["months"]]
    assert len(months) == 12
    assert months[0] == D(2027, 6, 1) and months[-1] == FIRST
    assert months == sorted(months, reverse=True)
    assert count()["first"] == FIRST


def test_started_and_reported_count_in_the_laboratory_month(make_audit, modules_on):
    # 03:30 UTC on 2027-03-01 is 22:30 on the 28th of February in New York.
    late = plan(make_audit)
    stamp(late, started=utc(2027, 3, 1, 3, 30))
    # 02:30 UTC on 2027-04-01 is 22:30 on 31 March; 04:30 UTC is 00:30 on 1 April.
    evening = plan(make_audit)
    stamp(evening, started=utc(2027, 4, 1, 2, 30))
    after_midnight = plan(make_audit)
    stamp(after_midnight, started=utc(2027, 4, 1, 4, 30))
    # A report at 03:00 UTC on 2027-06-01 was signed on the evening of 31 May.
    signed = plan(make_audit)
    stamp(signed, started=utc(2027, 5, 20, 12), reported=utc(2027, 6, 1, 3))

    table = {row["month"]: row for row in count()["months"]}
    assert table[D(2027, 2, 1)]["started"] == 1
    assert table[D(2027, 3, 1)]["started"] == 1
    assert table[D(2027, 4, 1)]["started"] == 1
    assert table[D(2027, 5, 1)]["started"] == 1 and table[D(2027, 5, 1)]["reported"] == 1
    assert table[D(2027, 6, 1)]["reported"] == 0
    assert count()["month_totals"]["started"] == 4


def test_the_window_edges_are_laboratory_midnights(make_audit, modules_on):
    # 03:00 UTC on 2026-07-01 is 23:00 on 30 June: before the first month.
    outside_before = plan(make_audit)
    stamp(outside_before, started=utc(2026, 7, 1, 3))
    inside_first = plan(make_audit)
    stamp(inside_first, started=utc(2026, 7, 1, 5))
    # 02:00 UTC on 2027-07-01 is 22:00 on 30 June, this month; 04:30 UTC is already July.
    last_evening = plan(make_audit)
    stamp(last_evening, started=utc(2027, 7, 1, 2))
    outside_after = plan(make_audit)
    stamp(outside_after, started=utc(2027, 7, 1, 4, 30))
    table = {row["month"]: row for row in count()["months"]}
    assert table[FIRST]["started"] == 1
    assert table[D(2027, 6, 1)]["started"] == 1
    assert count()["month_totals"]["started"] == 2


def test_audits_outside_the_twelve_months_are_not_counted(make_audit, modules_on):
    old = plan(make_audit)
    stamp(old, started=utc(2025, 5, 1, 12), reported=utc(2025, 5, 9, 12))
    never_started = plan(make_audit)
    result = count()
    assert never_started.status == AuditStatus.PLANNED
    assert result["month_totals"] == dict.fromkeys(summary.MONTH_FIELDS, 0)
    assert result["months_counted"] is False


def test_months_counted_is_true_for_a_start_alone(make_audit, modules_on):
    stamp(plan(make_audit), started=utc(2027, 5, 1, 12))
    assert count()["months_counted"] is True


def test_months_counted_is_true_for_a_report_alone(make_audit, modules_on):
    # Started before the twelve months, reported inside them.
    stamp(plan(make_audit), started=utc(2026, 6, 20, 12), reported=utc(2026, 7, 2, 12))
    result = count()
    assert result["month_totals"]["started"] == 0 and result["month_totals"]["reported"] == 1
    assert result["months_counted"] is True


def test_reports_split_by_whether_the_audit_is_planned_from_a_programme(
    make_audit, quarterly, programme
):
    first, second = quarterly
    from_item = reported_audit(make_audit, [first])
    from_two = reported_audit(make_audit, [first, second])
    reported_audit(make_audit, [])
    removed_coverage = reported_audit(make_audit, [second])
    drop_coverage(removed_coverage)
    in_progress = plan(make_audit, [first])
    stamp(in_progress, started=utc(2027, 5, 12, 12))

    may = {row["month"]: row for row in count()["months"]}[D(2027, 5, 1)]
    assert from_item.status == AuditStatus.REPORTED and from_two.pk
    assert (may["started"], may["reported"]) == (5, 4)
    assert (may["from_programme"], may["not_from_programme"]) == (2, 2)
    totals = count()["month_totals"]
    assert totals["reported"] == totals["from_programme"] + totals["not_from_programme"] == 4


@pytest.mark.parametrize("zone", ["UTC", "Asia/Tokyo", "Pacific/Auckland", "America/Los_Angeles"])
def test_another_active_zone_does_not_change_the_months(make_audit, modules_on, zone):
    stamp(plan(make_audit), started=utc(2027, 4, 1, 2, 30), reported=utc(2027, 6, 1, 3))
    expected = count()
    with timezone.override(zone):
        assert count() == expected
    table = {row["month"]: row for row in expected["months"]}
    assert table[D(2027, 3, 1)]["started"] == 1 and table[D(2027, 5, 1)]["reported"] == 1


# ------------------------------------------------------------------------------ findings


def test_only_findings_of_reports_signed_in_the_twelve_months_count(make_audit, sup, modules_on):
    counted = reported_audit(make_audit)
    find(counted, sup)
    find(counted, sup, closed=True)
    find(counted, sup, "Observation", withdrawn=True)
    old = reported_audit(make_audit, reported=utc(2026, 6, 30, 12))
    find(old, sup)
    running = plan(make_audit)
    stamp(running, started=utc(2027, 5, 1, 12))
    find(running, sup)
    late = reported_audit(make_audit, reported=utc(2027, 7, 1, 4, 30))  # July 1 in New York
    find(late, sup)

    result = count()
    assert result["finding_totals"] == {"findings": 2, "closed": 1, "open": 1}
    assert [(row["label"], row["findings"]) for row in result["classes"]] == [("Correction", 2)]


def test_no_report_no_findings(make_audit, modules_on):
    result = count()
    assert result["classes"] == [] and result["areas"] == []
    assert result["finding_totals"] == {"findings": 0, "closed": 0, "open": 0}


def test_classes_ignore_case_and_spaces_and_show_the_least_label(make_audit, sup, modules_on):
    audit = reported_audit(make_audit)
    for name in ("Minor nonconformity", " minor nonconformity", "MINOR NONCONFORMITY  "):
        find(audit, sup, name, closed=name.startswith("MINOR"))
    for _ in range(4):
        find(audit, sup, "Observation")
    rows = {row["key"]: row for row in count()["classes"]}
    assert set(rows) == {"minor nonconformity", "observation"}
    minor = rows["minor nonconformity"]
    assert minor["label"] == "MINOR NONCONFORMITY"  # the least of the trimmed labels
    assert (minor["findings"], minor["closed"], minor["open"]) == (3, 1, 2)
    assert [row["key"] for row in count()["classes"]] == ["observation", "minor nonconformity"]


def test_closed_and_open_are_as_they_stand_today(make_audit, sup, modules_on):
    audit = reported_audit(make_audit)
    one = find(audit, sup)
    find(audit, sup)
    assert count()["finding_totals"] == {"findings": 2, "closed": 0, "open": 2}
    Finding.objects.filter(pk=one.pk).update(
        closed_at=utc(2027, 6, 1, 12), closed_by=sup, closure_note="Synthetic closure."
    )
    assert count()["finding_totals"] == {"findings": 2, "closed": 1, "open": 1}


def test_an_audit_planned_from_two_items_counts_a_finding_in_each_area(make_audit, quarterly, sup):
    first, second = quarterly
    audit = reported_audit(make_audit, [first, second])
    find(audit, sup, closed=True)
    find(audit, sup)
    rows = {row["key"]: row for row in count()["areas"]}
    assert set(rows) == {"receiving", "reporting"}
    for row in rows.values():
        assert (row["findings"], row["closed"], row["open"]) == (2, 1, 1)
    assert count()["finding_totals"]["findings"] == 2


def test_two_items_with_the_same_area_count_a_finding_once(make_audit, programme, aud, sup):
    one = add(programme, aud, area="Receiving")
    two = add(programme, aud, area=" receiving ")
    approve(programme, sup)
    audit = reported_audit(make_audit, [one, two])
    find(audit, sup)
    areas = count()["areas"]
    assert len(areas) == 1
    assert areas[0]["key"] == "receiving" and areas[0]["findings"] == 1
    assert areas[0]["label"] == "Receiving"  # the least trimmed label


def test_an_audit_planned_from_none_counts_apart_not_as_an_area(make_audit, quarterly, sup):
    first, _second = quarterly
    for _ in range(3):
        find(reported_audit(make_audit, []), sup)
    find(reported_audit(make_audit, [first]), sup)
    counted = count()
    assert [row["key"] for row in counted["areas"]] == ["receiving"]
    assert counted["unplanned"] == {"findings": 3, "closed": 0, "open": 3}
    assert counted["finding_totals"]["findings"] == 4


def test_a_removed_coverage_row_counts_as_planned_from_none(make_audit, quarterly, sup):
    first, _second = quarterly
    audit = reported_audit(make_audit, [first])
    find(audit, sup)
    drop_coverage(audit)
    counted = count()
    assert counted["areas"] == []
    assert counted["unplanned"]["findings"] == 1


def test_areas_sort_by_most_findings_then_name(make_audit, programme, aud, sup):
    items = [add(programme, aud, area=name) for name in ("Zeta", "Alpha", "Mid")]
    approve(programme, sup)
    find(reported_audit(make_audit, [items[0]]), sup)
    find(reported_audit(make_audit, [items[1]]), sup)
    busy = reported_audit(make_audit, [items[2]])
    find(busy, sup)
    find(busy, sup)
    assert [row["key"] for row in count()["areas"]] == ["mid", "alpha", "zeta"]


def test_an_item_whose_area_was_edited_shows_the_current_area(make_audit, quarterly, sup):
    first, _second = quarterly
    audit = reported_audit(make_audit, [first])
    find(audit, sup)
    ProgrammeItem.objects.filter(pk=first.pk).update(area="Specimen reception")
    assert [row["label"] for row in count()["areas"]] == ["Specimen reception"]


# ------------------------------------------------------------------------------ responses past


def late(make_audit, sup, days, **extra):
    """An open finding of a reported audit whose response date was `days` days before today."""
    audit = extra.pop("audit", None) or reported_audit(make_audit, reported=utc(2025, 1, 5, 12))
    return find(audit, sup, respond_by=TODAY - timedelta(days=days), **extra)


@pytest.mark.parametrize(
    "days,band",
    [
        (1, "days_30"),
        (30, "days_30"),
        (31, "days_90"),
        (90, "days_90"),
        (91, "longer"),
        (400, "longer"),
    ],
)
def test_band_boundaries(make_audit, sup, modules_on, days, band):
    assert summary.band_of(days) == band
    late(make_audit, sup, days)
    result = count()
    assert [row["by_band"] for row in result["past"]] == [
        [1 if key == band else 0 for key, *_rest in summary.PAST_BANDS]
    ]
    assert result["past_totals"]["total"] == 1 and result["past_totals"][band] == 1


def test_band_labels_and_order():
    assert [(key, label) for key, label, *_rest in summary.PAST_BANDS] == [
        ("days_30", "1 to 30 days"),
        ("days_90", "31 to 90 days"),
        ("longer", "More than 90 days"),
    ]


def test_a_response_due_today_or_later_is_not_past(make_audit, sup, modules_on):
    audit = reported_audit(make_audit)
    find(audit, sup, respond_by=TODAY)
    find(audit, sup, respond_by=TODAY + timedelta(days=5))
    find(audit, sup)  # no response date
    assert count()["past"] == []
    assert count()["past_totals"]["total"] == 0


def test_closed_and_withdrawn_findings_are_not_past(make_audit, sup, modules_on):
    audit = reported_audit(make_audit)
    late(make_audit, sup, 10, audit=audit, closed=True)
    late(make_audit, sup, 10, audit=audit, withdrawn=True)
    assert count()["past"] == []
    late(make_audit, sup, 10, audit=audit)
    assert count()["past_totals"]["total"] == 1


def test_findings_of_any_audit_count_whenever_it_reported(make_audit, sup, modules_on):
    long_ago = reported_audit(make_audit, reported=utc(2024, 3, 1, 12))
    late(make_audit, sup, 200, audit=long_ago)
    running = plan(make_audit)
    stamp(running, started=utc(2027, 5, 1, 12))
    late(make_audit, sup, 5, audit=running)
    result = count()
    assert result["past_totals"]["total"] == 2
    assert result["past_totals"]["by_band"] == [1, 0, 1]
    # They are not in the findings by class: neither audit reported in the twelve months.
    assert result["finding_totals"]["findings"] == 0


def test_past_by_class_most_first_with_totals(make_audit, sup, modules_on):
    audit = reported_audit(make_audit)
    late(make_audit, sup, 3, audit=audit, finding_class="Minor nonconformity")
    late(make_audit, sup, 40, audit=audit, finding_class=" minor nonconformity")
    late(make_audit, sup, 120, audit=audit, finding_class="MINOR NONCONFORMITY ")
    late(make_audit, sup, 2, audit=audit, finding_class="Observation")
    result = count()
    assert [(row["label"], row["total"], row["by_band"]) for row in result["past"]] == [
        ("MINOR NONCONFORMITY", 3, [1, 1, 1]),
        ("Observation", 1, [1, 0, 0]),
    ]
    assert result["past_totals"]["by_band"] == [2, 1, 1]
    assert result["past_totals"]["total"] == 4
