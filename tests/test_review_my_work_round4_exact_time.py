"""Verify which offset Definitions actually prints at and around a laboratory rollback."""

from datetime import UTC, datetime

import pytest

from tests.test_review_my_work_round3_exact_time import count_and_oldest

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("zone", "date_minute", "first_name", "first_offset", "second_name", "second_offset"),
    [
        ("America/New_York", "2026-11-01 01:57", "EDT", "-04:00", "EST", "-05:00"),
        ("Europe/Moscow", "2014-10-26 01:30", "MSK", "+04:00", "MSK", "+03:00"),
        ("America/St_Johns", "2026-11-01 01:00", "NDT", "-02:30", "NST", "-03:30"),
        ("Australia/Lord_Howe", "2026-04-05 01:30", "+11", "+11:00", "+1030", "+10:30"),
        ("Europe/London", "2026-10-25 01:59", "BST", "+01:00", "GMT", "+00:00"),
        ("America/St_Johns", "1917-09-17 01:30", "NDT", "-02:30:52", "NST", "-03:30:52"),
    ],
    ids=[
        "abbreviation-changes",
        "abbreviation-retained",
        "negative-half-hour",
        "half-hour-rollback",
        "back-to-utc",
        "historic-offset-with-seconds",
    ],
)
def test_repeated_minute_shows_its_actual_offset_on_each_pass(
    client, staff, settings, zone, date_minute, first_name, first_offset, second_name, second_offset
):
    settings.TIME_ZONE = zone
    first = datetime.fromisoformat(date_minute + first_offset)
    second = datetime.fromisoformat(date_minute + second_offset)
    count, oldest = count_and_oldest(client, staff, first.astimezone(UTC), second.astimezone(UTC))
    assert (oldest[0], count[0]) == (first.isoformat(), second.isoformat())
    assert [oldest[1], count[1]] == [
        f"{date_minute} {first_name} (UTC{first_offset})",
        f"{date_minute} {second_name} (UTC{second_offset})",
    ]


@pytest.mark.parametrize(
    ("zone", "logged", "counted", "oldest_label", "count_label"),
    [
        (
            "Australia/Lord_Howe",
            "2026-04-05T01:29:59+11:00",
            "2026-04-05T02:00:00+10:30",
            "2026-04-05 01:29 +11",
            "2026-04-05 02:00 +1030",
        ),
        (
            "America/New_York",
            "2026-03-08T01:59:59-05:00",
            "2026-03-08T03:00:00-04:00",
            "2026-03-08 01:59 EST",
            "2026-03-08 03:00 EDT",
        ),
        (
            "America/New_York",
            "2026-12-10T08:27:00-05:00",
            "2026-12-10T08:28:00-05:00",
            "2026-12-10 08:27 EST",
            "2026-12-10 08:28 EST",
        ),
        (
            "Asia/Kathmandu",
            "2026-10-31T23:59:00+05:45",
            "2026-11-01T00:00:00+05:45",
            "2026-10-31 23:59 +0545",
            "2026-11-01 00:00 +0545",
        ),
    ],
    ids=["just-outside-repeated-minutes", "spring-gap", "ordinary-winter-day", "fixed-offset"],
)
def test_unambiguous_times_show_only_the_laboratory_abbreviation(
    client, staff, settings, zone, logged, counted, oldest_label, count_label
):
    settings.TIME_ZONE = zone
    begin = datetime.fromisoformat(logged).astimezone(UTC)
    end = datetime.fromisoformat(counted).astimezone(UTC)
    count, oldest = count_and_oldest(client, staff, begin, end)
    assert oldest == (logged, oldest_label)
    assert count == (counted, count_label)
