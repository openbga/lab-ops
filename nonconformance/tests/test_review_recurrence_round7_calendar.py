"""Real watch expiries at a seconds-offset jump, a missing date and two midnights."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings

from nonconformance import recurrence
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import (
    AREA,
    at,
    correct,
    events_of,
    fresh,
    marks_of,
    other_world,
    raise_nc,
    reopen,
    watched,
)

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("zone", "next_day", "cutoff", "last_day", "period"),
    [
        (
            "Africa/Monrovia",
            date(1972, 1, 7),
            datetime(1972, 1, 7, 0, 44, 30, tzinfo=UTC),
            date(1972, 1, 6),
            730,
        ),
        (
            "Pacific/Kwajalein",
            date(1993, 8, 21),
            datetime(1993, 8, 21, 12, tzinfo=UTC),
            date(1993, 8, 20),
            1,
        ),
        (
            "Pacific/Kwajalein",
            date(1993, 8, 22),
            datetime(1993, 8, 21, 12, tzinfo=UTC),
            date(1993, 8, 20),
            1,
        ),
        (
            "America/St_Johns",
            date(2009, 11, 1),
            datetime(2009, 11, 1, 2, 30, tzinfo=UTC),
            date(2009, 10, 31),
            1,
        ),
    ],
    ids=["44-minute-30-second-gap", "missing-next-day", "missing-last-day", "two-midnights"],
)
def test_cutoff_agrees_with_raises_corrections_and_reopening(
    ctx, zone, next_day, cutoff, last_day, period
):
    closing_zone = ZoneInfo(zone)
    start = datetime.combine(next_day - timedelta(days=period + 1), time(12), tzinfo=closing_zone)
    with override_settings(TIME_ZONE=zone), at(start.astimezone(UTC)):
        world = watched(other_world(ctx), days=period)

    watch = world.watch
    before = cutoff - timedelta(microseconds=1)
    assert before.astimezone(closing_zone).date() == last_day
    assert cutoff.astimezone(closing_zone).date() >= next_day
    assert recurrence.start_of_day(next_day, closing_zone) == watch.ends_at == cutoff
    assert watch.ends_on == last_day
    assert events_of("capa.recurrence_watch_started").get().after["ends_on"] == last_day.isoformat()

    with override_settings(TIME_ZONE="UTC"):
        with at(before):
            inside = raise_nc(ctx.tech)
            corrected = raise_nc(ctx.tech, area="Other area")
        with at(cutoff):
            outside = raise_nc(ctx.tech)
            corrected_outside = raise_nc(ctx.tech, area="Other area")
            reopen(world)
        later = cutoff + timedelta(minutes=2)
        with at(later):
            # In St. John's the local date returns to October 31 after the first midnight.
            if zone == "America/St_Johns":
                assert later.astimezone(closing_zone).date() == last_day
            assert not recurrence.in_force(watch, later)
            assert not marks_of(raise_nc(ctx.tech))
            correct(ctx, corrected, area=AREA)
            correct(ctx, corrected_outside, area=AREA)
    assert [mark.watch_id for mark in marks_of(inside)] == [watch.pk]
    assert [mark.watch_id for mark in marks_of(corrected)] == [watch.pk]
    assert not marks_of(outside) and not marks_of(corrected_outside)
    assert fresh(watch).ended_at is None
    assert not events_of("capa.recurrence_watch_ended").exists()
