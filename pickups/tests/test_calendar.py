from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace

import pytest

from pickups.calendar import next_date, window


def test_scheduled_days_begin_and_end_inclusively():
    schedule = SimpleNamespace(
        first_on=date(2028, 2, 27), last_on=date(2028, 3, 2), weekdays=[3, 1]
    )
    leap_day = date(2028, 2, 29)
    assert next_date(schedule) == next_date(schedule, date(2027, 1, 1)) == leap_day
    assert next_date(schedule, leap_day) == schedule.last_on
    assert next_date(schedule, schedule.last_on) is None
    schedule.first_on = leap_day
    assert next_date(schedule) == leap_day
    schedule.weekdays = [0]
    assert next_date(schedule) is None


def test_unbounded_schedule_crosses_year_end_and_stops_at_last_representable_day():
    schedule = SimpleNamespace(first_on=date(2026, 12, 31), last_on=None, weekdays=[0])
    assert next_date(schedule) == date(2027, 1, 4)
    assert next_date(schedule, date.max - timedelta(days=1)) is None
    assert next_date(schedule, date.max) is None


@pytest.mark.parametrize(
    ("zone", "day", "starts_at", "ends_at", "opens", "closes"),
    [
        # Fall back. Both readings in the repeated hour are the first ones.
        ("America/New_York", "2026-11-01", "01:05", "01:30", "05:05", "05:30"),
        ("America/New_York", "2026-11-01", "01:05", "02:30", "05:05", "07:30"),
        # Spring forward. Move the missing start, preserving duration only if needed.
        ("America/New_York", "2026-03-08", "02:10", "03:50", "07:10", "07:50"),
        ("America/New_York", "2026-03-08", "02:30", "03:15", "07:30", "08:15"),
        ("America/New_York", "2026-03-08", "02:30", "03:30", "07:30", "08:30"),
        ("America/New_York", "2026-03-08", "01:40", "02:10", "06:40", "07:10"),
    ],
)
def test_window(zone, day, starts_at, ends_at, opens, closes):
    schedule = SimpleNamespace(
        time_zone=zone, starts_at=time.fromisoformat(starts_at), ends_at=time.fromisoformat(ends_at)
    )
    service_date = date.fromisoformat(day)
    assert window(schedule, service_date) == tuple(
        datetime.combine(service_date, time.fromisoformat(value), UTC) for value in [opens, closes]
    )
