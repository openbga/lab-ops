"""The first real instant of the day after a watch, including a clock jump across midnight."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings

from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import (
    AREA,
    at,
    correct,
    events_of,
    marks_of,
    other_world,
    raise_nc,
    watched,
)

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("zone", "last_day", "first_next", "first_wall_time"),
    [
        ("America/Toronto", date(1919, 3, 30), datetime(1919, 3, 31, 4, 30, tzinfo=UTC), "00:30"),
        ("America/Sao_Paulo", date(2018, 11, 3), datetime(2018, 11, 4, 3, tzinfo=UTC), "01:00"),
    ],
    ids=["jump-straddles-midnight", "jump-starts-at-midnight"],
)
def test_new_and_corrected_records_stop_at_the_first_instant_of_the_next_day(
    ctx, zone, last_day, first_next, first_wall_time
):
    closing_zone = ZoneInfo(zone)
    last = first_next - timedelta(microseconds=1)
    assert last.astimezone(closing_zone).date() == last_day
    assert first_next.astimezone(closing_zone).date() == last_day + timedelta(days=1)
    assert first_next.astimezone(closing_zone).strftime("%H:%M") == first_wall_time
    start = datetime.combine(last_day - timedelta(days=1), time(12), tzinfo=closing_zone)
    with override_settings(TIME_ZONE=zone), at(start.astimezone(UTC)):
        world = watched(other_world(ctx), days=1)

    # A later change to the configured zone has no bearing on the signed watch.
    with override_settings(TIME_ZONE="UTC"):
        with at(last):
            inside = raise_nc(ctx.tech)
            inside_later = raise_nc(ctx.tech, area="Shipping")
        with at(first_next):
            outside = raise_nc(ctx.tech)
            outside_later = raise_nc(ctx.tech, area="Shipping")
        with at(first_next + timedelta(days=2)):
            correct(ctx, inside_later, area=AREA)
            correct(ctx, outside_later, area=AREA)

    for nc in (inside, inside_later):
        assert [mark.watch_id for mark in marks_of(nc)] == [world.watch.pk]
    start_event = events_of("capa.recurrence_watch_started").get()
    outside_marks = [len(marks_of(nc)) for nc in (outside, outside_later)]
    assert (
        world.watch.ends_at == first_next
        and world.watch.ends_on == last_day
        and start_event.after["ends_on"] == last_day.isoformat()
        and outside_marks == [0, 0]
    ), (
        f"First instant of the next day: {first_next.isoformat()}; cutoff: "
        f"{world.watch.ends_at.isoformat()}; stored/audited last day: {world.watch.ends_on} / "
        f"{start_event.after['ends_on']}; marks on next-day raise and later correction: "
        f"{outside_marks}"
    )
