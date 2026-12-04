"""Chronology, closing-column changes, and exact cutoffs under the laboratory's DST rules."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import DatabaseError, connection, transaction
from django.test import override_settings

from nonconformance import recurrence
from nonconformance.models import CAPA_ACTIVE_STATUSES, Capa, RecurrenceWatch
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import at, fresh, marks_of, raise_nc, watched
from nonconformance.tests.test_recurrence_round1_fixes import raw_reopen

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("status", CAPA_ACTIVE_STATUSES)
def test_any_transition_out_of_closed_ends_once_and_rolls_back_with_the_parent(ctx, status):
    watched(ctx)
    with transaction.atomic():
        raw_reopen(ctx.capa, status)
        assert fresh(ctx.watch).ended_at is not None
        transaction.set_rollback(True)
    assert fresh(ctx.capa).is_closed and fresh(ctx.watch).ended_at is None
    raw_reopen(ctx.capa, status)
    ended = fresh(ctx.watch)
    assert ended.ended_by_id is None and ended.ended_at is not None
    with pytest.raises(DatabaseError, match="recorded once"), transaction.atomic():
        RecurrenceWatch.objects.filter(pk=ended.pk).update(ended_by=ctx.lead)


def test_rewriting_closing_columns_without_a_transition_keeps_the_watch(ctx):
    watched(ctx)
    row = Capa.objects.filter(pk=ctx.capa.pk)
    row.update(closure_note="Synthetic clarification in the previous layout")
    row.update(status="closed", closed_at=fresh(ctx.capa).closed_at)
    for values in ({"closed_at": None}, {"status": "implementing"}, {"closed_by": None}):
        with pytest.raises(DatabaseError, match="capa_closed"), transaction.atomic():
            row.update(**values)
    assert fresh(ctx.capa).is_closed and fresh(ctx.watch).ended_at is None


@pytest.mark.parametrize("before_start", [True, False], ids=["before-start", "after-natural-end"])
def test_an_immutable_early_end_lies_within_the_watch(ctx, before_start):
    watched(ctx)
    watch = ctx.watch
    end = (
        watch.started_at - timedelta(seconds=1)
        if before_start
        else watch.ends_at + timedelta(seconds=1)
    )
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE nonconformance_recurrencewatch SET ended_at = %s WHERE id = %s",
                [end, watch.pk],
            )
    except DatabaseError:
        pass
    assert fresh(watch).ended_at is None, "PostgreSQL retained an impossible early end"


@pytest.mark.parametrize(
    ("zone", "closed", "last", "end"),
    [
        (
            "America/Havana",
            datetime(2025, 10, 31, 17, tzinfo=UTC),
            date(2025, 11, 1),
            datetime(2025, 11, 2, 4, tzinfo=UTC),
        ),
        (
            "America/Havana",
            datetime(2025, 3, 7, 17, tzinfo=UTC),
            date(2025, 3, 8),
            datetime(2025, 3, 9, 5, tzinfo=UTC),
        ),
        (
            "Australia/Lord_Howe",
            datetime(2025, 10, 4, 1, tzinfo=UTC),
            date(2025, 10, 5),
            datetime(2025, 10, 5, 13, tzinfo=UTC),
        ),
        (
            "Australia/Lord_Howe",
            datetime(2025, 4, 5, 1, tzinfo=UTC),
            date(2025, 4, 6),
            datetime(2025, 4, 6, 13, 30, tzinfo=UTC),
        ),
    ],
    ids=["repeated-midnight", "skipped-midnight", "half-hour-forward", "half-hour-back"],
)
def test_stored_cutoff_and_marking_agree_across_offset_changes(ctx, zone, closed, last, end):
    with override_settings(TIME_ZONE=zone):
        watched(ctx, days=1, when=closed)
    watch = fresh(ctx.watch)
    assert (watch.ends_on, watch.ends_at) == (last, end)
    with override_settings(TIME_ZONE="UTC"):
        for moment, covered in [(end - timedelta(microseconds=1), True), (end, False)]:
            with at(moment):
                nc = raise_nc(ctx.tech)
            assert recurrence.in_force(watch, moment) == covered
            assert [m.watch_id for m in marks_of(nc)] == ([watch.pk] if covered else [])


def test_two_occurrences_of_the_same_wall_time_straddle_the_closing(ctx):
    from zoneinfo import ZoneInfo

    zone = "America/New_York"
    with override_settings(TIME_ZONE=zone):
        watched(ctx, when=datetime(2026, 11, 1, 6, tzinfo=UTC))
        wall_time = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo(zone))
        for fold in (0, 1):
            moment = wall_time.replace(fold=fold).astimezone(UTC)
            with at(moment):
                nc = raise_nc(ctx.tech)
            assert recurrence.in_force(ctx.watch, moment) == bool(fold)
            assert [m.watch_id for m in marks_of(nc)] == ([ctx.watch.pk] if fold else [])


def test_typed_period_and_source_are_required_on_the_second_signed_record(ctx):
    from nonconformance import capa_services
    from nonconformance.tests.test_recurrence import AREA, prepare, sign_facts

    prepare(ctx, (AREA, "internal"), ("", "audit"))
    current = fresh(ctx.capa)
    for value in (None, True, 1.5, "730", -1):
        facts = capa_services.closing_facts(current)
        facts["recurrence_watch"]["days"] = value
        assert not sign_facts(ctx, current, facts)
    for value in (None, True, 42, [], "  "):
        facts = capa_services.closing_facts(current)
        facts["nonconformances"][1]["source"] = value
        assert not sign_facts(ctx, current, facts)
