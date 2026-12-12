# ruff: noqa: F811
"""Audit programme coverage (internal_audits.coverage): how the period splits into parts, which
part an audit counts in, the state of each part and the findings counted. Synthetic data only."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.utils import timezone

from attachments.inspection import inspect_bytes
from internal_audits import coverage, services
from internal_audits.models import Audit, AuditCoverage, ProgrammeItem
from internal_audits.tests.conftest import go, prepare_and_sign
from internal_audits.tests.test_programme_services import (  # noqa: F401  (fixtures and helpers)
    add,
    approve,
    remove,
    write,
)
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db

D = date


# ------------------------------------------------------------------------------ windows (pure)


def test_whole_months_split_evenly():
    first, last = D(2027, 1, 1), D(2027, 12, 31)
    assert coverage.windows(first, last, 1) == [(first, last)]
    assert coverage.windows(first, last, 2) == [
        (D(2027, 1, 1), D(2027, 6, 30)),
        (D(2027, 7, 1), D(2027, 12, 31)),
    ]
    assert coverage.windows(first, last, 3)[1] == (D(2027, 5, 1), D(2027, 8, 31))
    months = coverage.windows(first, last, 12)
    assert months[1] == (D(2027, 2, 1), D(2027, 2, 28))
    assert months[-1] == (D(2027, 12, 1), D(2027, 12, 31))


def test_a_leap_february_ends_on_the_29th():
    assert coverage.windows(D(2028, 1, 1), D(2028, 12, 31), 12)[1] == (
        D(2028, 2, 1),
        D(2028, 2, 29),
    )


def test_a_period_across_years_of_whole_months():
    parts = coverage.windows(D(2026, 7, 1), D(2027, 6, 30), 4)
    assert parts == [
        (D(2026, 7, 1), D(2026, 9, 30)),
        (D(2026, 10, 1), D(2026, 12, 31)),
        (D(2027, 1, 1), D(2027, 3, 31)),
        (D(2027, 4, 1), D(2027, 6, 30)),
    ]


def test_uneven_month_counts_fall_back_to_days():
    first, last = D(2027, 1, 1), D(2027, 12, 31)  # 12 months do not split in 5
    parts = coverage.windows(first, last, 5)
    assert len(parts) == 5
    assert any(start.day != 1 for start, _end in parts)
    six = coverage.windows(D(2027, 1, 1), D(2027, 6, 30), 4)  # 6 months in 4
    assert six[0][0] == D(2027, 1, 1) and six[-1][1] == D(2027, 6, 30)
    assert any(start.day != 1 for start, _end in six)


def test_a_period_not_on_month_boundaries_splits_by_days():
    parts = coverage.windows(D(2027, 1, 15), D(2027, 7, 14), 2)
    assert len(parts) == 2 and parts[0][0] == D(2027, 1, 15) and parts[1][1] == D(2027, 7, 14)


@pytest.mark.parametrize(
    "first,last,count",
    [
        (D(2027, 1, 15), D(2027, 1, 24), 3),
        (D(2027, 1, 1), D(2027, 12, 31), 7),
        (D(2027, 3, 3), D(2028, 3, 2), 12),
        (D(2027, 2, 1), D(2027, 4, 30), 2),
        (D(2027, 1, 1), D(2027, 1, 1), 5),
        (D(2027, 1, 1), D(2029, 12, 31), 11),
    ],
)
def test_day_split_covers_the_period_without_gaps_or_overlaps(first, last, count):
    parts = coverage.windows(first, last, count)
    assert parts[0][0] == first and parts[-1][1] == last
    for (_a, end), (start, _b) in zip(parts, parts[1:], strict=False):
        assert start == end + timedelta(days=1)
    assert all(start <= end for start, end in parts)
    assert len(parts) == min(count, (last - first).days + 1)


def test_more_audits_than_days_gives_a_part_per_day():
    parts = coverage.windows(D(2027, 1, 1), D(2027, 1, 3), 12)
    assert parts == [(D(2027, 1, d), D(2027, 1, d)) for d in (1, 2, 3)]


# ------------------------------------------------------------------------------ states


@pytest.fixture
def programme(modules_on, aud):
    return write(aud)  # 2027-01-01 .. 2027-12-31


@pytest.fixture
def quarterly(programme, aud, sup):
    """Item 1: four audits in 2027 (quarters), approved."""
    item = add(programme, aud, audits_due=4)
    approve(programme, sup)
    return ProgrammeItem.objects.get(pk=item.pk)


def rows(programme, today, audits=None):
    audits = Audit.objects.all() if audits is None else audits
    return {row.item.number: row for row in coverage.programme_coverage(programme, today, audits)}


def states(row):
    return [window.state for window in row.windows]


def begin(audit, at, auditors, sup, *, report=None, findings=()):
    """Start (and perhaps report) the audit with the clock at `at`."""
    with happened_at(at):
        for who in (sup, *auditors):
            go(
                services.state_independence,
                who,
                audit,
                reason="The work selected is outside my responsibilities.",
            )
        audit = go(services.start, sup, audit, reason="The audit team is ready to begin.")
        for values in findings:
            go(
                services.record_finding,
                sup,
                audit,
                statement="Two tubes unlabelled.",
                finding_class=values.get("finding_class", "Correction"),
                requirement="SOP-TEST-001 4.2",
                evidence="Tubes T-1.",
                respond_by=values.get("respond_by"),
                reason="Document the inspection evidence.",
            )
        if report:
            go(
                services.add_examined,
                auditors[0],
                audit,
                kind="ticket",
                number=report().number,
                note="Looked at it.",
                reason="Support the audit conclusions.",
            )
            go(
                services.add_files,
                auditors[0],
                audit,
                description="Balance log",
                files=[inspect_bytes("balance-log.txt", b"08:00 ok\n")],
                reason="Keep the supporting evidence.",
            )
            audit = prepare_and_sign(sup, audit, summary="In order.")
    return audit


@pytest.fixture
def classes(modules_on, sup):
    return services.save_settings(
        actor=sup,
        expected_revision=0,
        action_classes="Correction",
        other_classes="Observation",
    )


def planned_from(make_audit, item, day, **extra):
    items = item if isinstance(item, list) else [item]
    return make_audit(items=items, planned_from=day, planned_to=day + timedelta(days=2), **extra)


def test_no_audit_gives_overdue_due_and_not_yet_due(quarterly, programme):
    row = rows(programme, D(2027, 5, 5))[1]
    assert states(row) == [
        coverage.OVERDUE,
        coverage.DUE,
        coverage.LATER,
        coverage.LATER,
    ]
    assert row.overdue == 1 and row.audited == 0 and row.falls_due
    assert [w.label for w in row.windows] == ["Overdue", "Due", "Not yet due", "Not yet due"]


def test_before_the_period_nothing_is_due(quarterly, programme):
    assert set(states(rows(programme, D(2026, 12, 6))[1])) == {coverage.LATER}


def test_after_the_period_every_part_is_overdue(quarterly, programme):
    assert set(states(rows(programme, D(2028, 1, 2))[1])) == {coverage.OVERDUE}


def test_a_planned_audit_marks_its_part_planned(quarterly, programme, make_audit):
    audit = planned_from(make_audit, quarterly, D(2027, 8, 10))
    row = rows(programme, D(2027, 1, 20))[1]
    assert states(row) == [coverage.DUE, coverage.LATER, coverage.PLANNED, coverage.LATER]
    assert row.windows[2].audits == [audit]


def test_planned_wins_over_due_in_the_current_part(quarterly, programme, make_audit):
    planned_from(make_audit, quarterly, D(2027, 5, 20))
    assert rows(programme, D(2027, 5, 5))[1].windows[1].state == coverage.PLANNED


def test_a_planned_audit_not_started_by_the_end_of_its_part_is_overdue(
    quarterly, programme, make_audit
):
    planned_from(make_audit, quarterly, D(2027, 2, 10))
    row = rows(programme, D(2027, 4, 1))[1]
    assert row.windows[0].state == coverage.OVERDUE
    assert len(row.windows[0].audits) == 1


def test_a_started_audit_is_in_progress_even_after_its_part_ends(
    quarterly, programme, make_audit, aud, sup, classes
):
    audit = planned_from(make_audit, quarterly, D(2027, 4, 20), auditors=[aud])
    begin(audit, datetime(2027, 4, 22, 15, 0, tzinfo=UTC), [aud], sup)
    assert rows(programme, D(2027, 5, 1))[1].windows[1].state == coverage.IN_PROGRESS
    assert rows(programme, D(2027, 9, 1))[1].windows[1].state == coverage.IN_PROGRESS


def test_a_reported_audit_marks_its_part_audited(
    quarterly, programme, make_audit, aud, sup, classes, make_ticket
):
    audit = planned_from(make_audit, quarterly, D(2027, 1, 20), auditors=[aud])
    audit = begin(audit, datetime(2027, 1, 22, 15, 0, tzinfo=UTC), [aud], sup, report=make_ticket)
    row = rows(programme, D(2027, 6, 1))[1]
    assert states(row) == [
        coverage.AUDITED,
        coverage.DUE,
        coverage.LATER,
        coverage.LATER,
    ]
    assert row.audited == 1 and row.overdue == 0
    assert row.windows[0].audits[0].pk == audit.pk


def test_a_started_audit_counts_on_the_day_it_started_not_planned(
    quarterly, programme, make_audit, aud, sup, classes
):
    audit = planned_from(make_audit, quarterly, D(2027, 11, 10), auditors=[aud])
    begin(audit, datetime(2027, 2, 3, 15, 0, tzinfo=UTC), [aud], sup)
    row = rows(programme, D(2027, 6, 1))[1]
    assert [len(w.audits) for w in row.windows] == [1, 0, 0, 0]


def test_the_laboratory_time_zone_decides_the_day(
    quarterly, programme, make_audit, aud, aud2, sup, classes, settings
):
    settings.TIME_ZONE = "America/New_York"  # UTC-4 on 1 April 2027: local midnight is 04:00 UTC
    late = planned_from(make_audit, quarterly, D(2027, 6, 1), auditors=[aud])
    early = planned_from(make_audit, quarterly, D(2027, 6, 1), auditors=[aud])
    begin(late, datetime(2027, 4, 1, 3, 59, tzinfo=UTC), [aud], sup)  # 31 March, 23:59 local
    begin(early, datetime(2027, 4, 1, 4, 0, tzinfo=UTC), [aud], sup)  # 1 April, 00:00 local
    row = rows(programme, D(2027, 6, 1))[1]
    assert coverage.counted_day(Audit.objects.get(pk=late.pk)) == D(2027, 3, 31)
    assert coverage.counted_day(Audit.objects.get(pk=early.pk)) == D(2027, 4, 1)
    assert [a.pk for a in row.windows[0].audits] == [late.pk]
    assert [a.pk for a in row.windows[1].audits] == [early.pk]


def test_the_period_edges_belong_to_the_period(quarterly, programme, make_audit):
    first = planned_from(make_audit, quarterly, D(2027, 1, 1))
    last = planned_from(make_audit, quarterly, D(2027, 12, 31))
    row = rows(programme, D(2027, 1, 1))[1]
    assert row.windows[0].audits == [first] and row.windows[3].audits == [last]
    assert row.outside == []


def test_audits_outside_the_period_are_listed_apart(quarterly, programme, make_audit):
    before = planned_from(make_audit, quarterly, D(2026, 12, 31))
    after = planned_from(make_audit, quarterly, D(2028, 1, 1))
    inside = planned_from(make_audit, quarterly, D(2027, 3, 1))
    row = rows(programme, D(2027, 6, 1))[1]
    assert row.outside == [before, after]
    assert row.audits == [before, inside, after]
    assert all(audit not in window.audits for window in row.windows for audit in (before, after))
    assert row.windows[0].state == coverage.OVERDUE, "Outside audits do not satisfy a part."


def test_audits_taken_off_the_plan_are_not_counted(quarterly, programme, make_audit, sup):
    audit = planned_from(make_audit, quarterly, D(2027, 2, 1))
    AuditCoverage.objects.filter(audit=audit).update(removed_at=timezone.now(), removed_by=sup)
    row = rows(programme, D(2027, 6, 1))[1]
    assert row.audits == [] and row.windows[0].state == coverage.OVERDUE


def test_audits_outside_the_readers_queryset_are_not_counted(quarterly, programme, make_audit):
    planned_from(make_audit, quarterly, D(2027, 2, 1))
    row = rows(programme, D(2027, 1, 5), audits=Audit.objects.none())[1]
    assert row.audits == [] and row.windows[0].state == coverage.DUE


def test_an_audit_planned_from_two_items_counts_for_both(
    quarterly, programme, make_audit, aud, sup
):
    other = add(programme, aud, area="Reporting", audits_due=1)
    approve(programme, sup)
    audit = planned_from(make_audit, [quarterly, other], D(2027, 2, 1))
    found = rows(programme, D(2027, 1, 5))
    assert found[1].audits == [audit] and found[2].audits == [audit]
    assert found[2].windows[0].audits == [audit]


# ------------------------------------------------------------------------------ findings


def test_open_and_overdue_findings_are_counted_per_item(
    quarterly, programme, make_audit, aud, sup, classes
):
    audit = planned_from(make_audit, quarterly, D(2027, 2, 1), auditors=[aud])
    audit = begin(
        audit,
        datetime(2027, 2, 3, 15, 0, tzinfo=UTC),
        [aud],
        sup,
        findings=[
            {"respond_by": D(2027, 2, 20)},  # open, past by June
            {"respond_by": D(2027, 12, 1)},  # open, not yet due
            {"finding_class": "Observation"},  # open, no date
            {"respond_by": D(2027, 2, 20)},  # withdrawn below
        ],
    )
    from internal_audits.models import Finding

    withdrawn = Finding.objects.filter(audit=audit).order_by("number").last()
    with happened_at(datetime(2027, 2, 4, 15, 0, tzinfo=UTC)):
        go(services.withdraw_finding, sup, audit, finding=withdrawn, reason="Entered twice.")
    row = rows(programme, D(2027, 6, 1))[1]
    assert (row.open_findings, row.overdue_findings) == (3, 1)
    assert rows(programme, D(2027, 2, 10))[1].overdue_findings == 0


def test_findings_of_audits_taken_off_the_item_are_not_counted(
    quarterly, programme, make_audit, aud, sup, classes
):
    audit = planned_from(make_audit, quarterly, D(2027, 2, 1), auditors=[aud])
    begin(
        audit,
        datetime(2027, 2, 3, 15, 0, tzinfo=UTC),
        [aud],
        sup,
        findings=[{"respond_by": D(2027, 2, 20)}],
    )
    assert rows(programme, D(2027, 6, 1))[1].open_findings == 1
    AuditCoverage.objects.filter(audit=audit).update(removed_at=timezone.now(), removed_by=sup)
    assert rows(programme, D(2027, 6, 1))[1].open_findings == 0


# ------------------------------------------------------------------------------ not falling due


def test_unapproved_and_removed_items_have_no_windows(programme, aud, sup, make_audit):
    live = add(programme, aud, audits_due=2)
    gone = add(programme, aud, area="Dropped", audits_due=2)
    approve(programme, sup)
    audit = planned_from(make_audit, gone, D(2027, 2, 1))
    waiting = add(programme, aud, area="Waiting", audits_due=2)
    remove(programme, aud, gone, reason="Out of scope.")
    result = coverage.programme_coverage(programme, D(2027, 6, 1), Audit.objects.all())
    assert [row.item.pk for row in result] == [live.pk, waiting.pk, gone.pk], "Removed last."
    by_pk = {row.item.pk: row for row in result}
    assert by_pk[live.pk].falls_due and len(by_pk[live.pk].windows) == 2
    assert by_pk[waiting.pk].windows == [] and not by_pk[waiting.pk].falls_due
    assert by_pk[gone.pk].windows == [] and by_pk[gone.pk].audits == [audit]
    assert by_pk[gone.pk].overdue == 0


def test_item_counts(programme, aud, sup):
    add(programme, aud)
    add(programme, aud, area="Second")
    approve(programme, sup)
    third = add(programme, aud, area="Third")
    add(programme, aud, area="Fourth")
    remove(programme, aud, third, reason="Out of scope.")
    other = write(aud)
    assert coverage.item_counts([programme.pk, other.pk]) == {
        programme.pk: {"programme_id": programme.pk, "live": 3, "approved": 2}
    }
