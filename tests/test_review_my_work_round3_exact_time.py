"""Check the visible local times and the instants represented by the Definitions sheet."""

import re
from datetime import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from desk.story import happened_at
from tests.test_dashboard_rows import make_tickets
from tests.test_review_my_work_round2_times import times

pytestmark = pytest.mark.django_db


def count_and_oldest(client, staff, begin, end):
    reader = staff("clock-reader", "technical")
    with happened_at(begin):
        make_tickets(reader, 1)
    with happened_at(end), timezone.override("Asia/Tokyo"):
        client.force_login(reader)
        response = client.get(reverse("dashboard"))
        assert timezone.get_current_timezone_name() == "Asia/Tokyo"
    assert response.status_code == 200
    sheet = response.text.split('id="dashboard-definitions"', 1)[1]
    [count] = times(sheet.split("<dl", 1)[0])
    definition = re.search(r"<dt>Unassigned in my teams</dt><dd>(.*?)</dd>", sheet, re.DOTALL)
    assert definition and "Oldest logged" in definition[1]
    [oldest] = times(definition[1])
    return count, oldest


@pytest.mark.parametrize(
    ("zone", "logged_at", "counted_at", "logged_text", "count_text"),
    [
        (
            "America/St_Johns",
            "2026-11-01T01:29:00-02:30",
            "2026-11-01T01:30:00-02:30",
            "2026-11-01 01:29 NDT",
            "2026-11-01 01:30 NDT",
        ),
        (
            "America/St_Johns",
            "2026-11-01T01:29:00-03:30",
            "2026-11-01T01:30:00-03:30",
            "2026-11-01 01:29 NST",
            "2026-11-01 01:30 NST",
        ),
        (
            "America/St_Johns",
            "2026-11-01T01:30:00-02:30",
            "2026-11-01T01:30:00-03:30",
            "2026-11-01 01:30 NDT",
            "2026-11-01 01:30 NST",
        ),
        (
            "Australia/Lord_Howe",
            "2026-10-04T01:59:00+10:30",
            "2026-10-04T02:31:00+11:00",
            "2026-10-04 01:59 +1030",
            "2026-10-04 02:31 +11",
        ),
        (
            "America/Phoenix",
            "2026-10-31T23:59:00-07:00",
            "2026-11-01T00:01:00-07:00",
            "2026-10-31 23:59 MST",
            "2026-11-01 00:01 MST",
        ),
        (
            "Asia/Kathmandu",
            "2026-12-20T23:59:00+05:45",
            "2026-12-21T00:01:00+05:45",
            "2026-12-20 23:59 +0545",
            "2026-12-21 00:01 +0545",
        ),
    ],
    ids=["first-pass", "second-pass", "across-both-passes", "spring-skip", "no-dst", "numeric"],
)
def test_definitions_identify_both_local_times(
    client, staff, settings, zone, logged_at, counted_at, logged_text, count_text
):
    settings.TIME_ZONE = zone
    count, oldest = count_and_oldest(
        client, staff, datetime.fromisoformat(logged_at), datetime.fromisoformat(counted_at)
    )
    assert count[0] == counted_at and count_text in count[1]
    assert oldest[0] == logged_at and logged_text in oldest[1]


def test_repeated_hour_with_unchanged_zone_abbreviation_is_distinguishable(client, staff, settings):
    settings.TIME_ZONE = "Europe/Moscow"
    first = "2014-10-26T01:30:00+04:00"
    second = "2014-10-26T01:30:00+03:00"
    count, oldest = count_and_oldest(
        client, staff, datetime.fromisoformat(first), datetime.fromisoformat(second)
    )
    assert (oldest[0], count[0]) == (first, second)
    assert "2014-10-26 01:30 MSK" in oldest[1] and "2014-10-26 01:30 MSK" in count[1]
    assert oldest[1] != count[1], "The two instants have identical visible times in Definitions"
