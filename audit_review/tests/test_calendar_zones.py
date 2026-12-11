"""A review period follows organization dates. Hours and holidays follow the calendar."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection

from audit_review.hours import open_hours
from service_levels.models import BusinessCalendar, Holiday

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "organization, zone, hour, weekday, start, end, shift",
    [
        ("Etc/GMT+12", "Pacific/Kiritimati", 23, "wed", "01:00", "02:00", 2),
        ("Pacific/Kiritimati", "Etc/GMT+12", 0, "sat", "22:00", "23:00", -2),
        ("America/Los_Angeles", "Europe/Paris", 23, "tue", "08:00", "09:00", 1),
    ],
)
def test_organization_day_includes_the_correct_calendar_dates(
    settings, organization, zone, hour, weekday, start, end, shift
):
    settings.TIME_ZONE = organization
    monday = date(2026, 1, 19)
    moment = datetime(2026, 1, 19, hour, 15, tzinfo=ZoneInfo(organization))
    calendar = BusinessCalendar.objects.create(
        name="Regional hours", timezone=zone, hours={weekday: [[start, end]]}
    )

    def inside():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT %s::timestamptz <@ %s::tstzmultirange",
                (moment, open_hours(calendar, monday, monday)),
            )
            return cursor.fetchone()[0]

    assert inside()
    Holiday.objects.create(
        calendar=calendar, name="Local holiday", date=monday + timedelta(days=shift)
    )
    assert not inside()
