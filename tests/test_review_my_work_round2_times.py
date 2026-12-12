"""Check the timestamps in the HTML, including the date-only quality rows and the ISO week."""

import re
from datetime import UTC, datetime
from html import unescape
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from accounts.models import User
from desk.story import happened_at
from desk.tests.test_story import seed

pytestmark = pytest.mark.django_db


def times(fragment):
    return re.findall(r'<time datetime="([^"]+)">([^<]+)</time>', fragment)


def test_rows_and_definitions_show_laboratory_dates_times_and_offsets(
    client, settings, monkeypatch
):
    settings.TIME_ZONE = "America/New_York"
    lab = ZoneInfo(settings.TIME_ZONE)
    # Sunday 23:46 in the laboratory. Tokyo has already started the following ISO week.
    counted_at = datetime(2026, 12, 28, 4, 46, tzinfo=UTC)
    local_count = counted_at.astimezone(lab)
    seed(monkeypatch, datetime(2026, 12, 27, 8, tzinfo=UTC))
    exercised = set()
    with happened_at(counted_at), timezone.override("Asia/Tokyo"):
        for name in (
            "demo_client_services",
            "demo_account_manager",
            "demo_technical",
            "demo_supervisor",
        ):
            client.force_login(User.objects.get(username=name))
            result = client.get(reverse("dashboard"))
            assert result.status_code == 200
            assert timezone.get_current_timezone_name() == "Asia/Tokyo"
            dateline = re.search(r'<p class="vr-dateline">(.*?)</p>', result.text, re.S)[1]
            assert times(dateline) == [
                ("2026-12-27", "Sun 2026-12-27"),
                (local_count.isoformat(), "23:46"),
            ]
            assert "Week 52" in dateline
            sheet = result.text.split('id="dashboard-definitions"', 1)[1]
            assert times(sheet.split("<dl", 1)[0]) == [
                (local_count.isoformat(), "2026-12-27 23:46 EST")
            ]

            for item in result.context["queues"]:
                assert not item.failed
                entry = re.search(rf'data-row="{item.row.key}".*?>(.*?)</a>', result.text, re.S)[1]
                definition = re.search(
                    rf"<dt>{re.escape(item.label)}</dt><dd>(.*?)</dd>", sheet, re.S
                )[1]
                if item.oldest_at is None:
                    assert times(entry) == times(definition) == []
                    continue
                exercised.add(item.row.key)
                if item.oldest_is_date:
                    expected = item.oldest_at.isoformat()
                    assert times(entry) == times(definition) == [(expected, expected)]
                else:
                    local_oldest = item.oldest_at.astimezone(lab)
                    assert times(definition) == [
                        (local_oldest.isoformat(), local_oldest.strftime("%Y-%m-%d %H:%M %Z"))
                    ]
                    [(machine_readable, age)] = times(entry)
                    assert machine_readable == local_oldest.isoformat()
                    assert age and "ago" in unescape(strip_tags(entry))
    assert exercised == {
        "my-open",
        "unassigned",
        "waiting-for-answer",
        "waiting-on-client",
        "complaints-undecided",
        "complaints-review",
        "complaints-over-age",
        "corrective-actions",
        "capa-actions",
        "to-read",
        "findings-overdue",
        "my-overdue-software-reviews",
        "my-upcoming-software-reviews",
    }


@pytest.mark.parametrize(
    ("begin", "end"),
    [
        (datetime(2026, 3, 8, 6, 57, tzinfo=UTC), datetime(2026, 3, 8, 7, 3, tzinfo=UTC)),
        (datetime(2026, 11, 1, 5, 57, tzinfo=UTC), datetime(2026, 11, 1, 6, 3, tzinfo=UTC)),
    ],
    ids=["spring-forward", "fall-back"],
)
def test_age_and_definitions_identify_the_times_on_both_sides_of_a_clock_change(
    client, staff, settings, begin, end
):
    from tests.test_dashboard_rows import make_tickets

    settings.TIME_ZONE = "America/New_York"
    reader = staff("elapsed-time-reader", "technical")
    with happened_at(begin):
        make_tickets(reader, 1)
    client.force_login(reader)
    with happened_at(end), timezone.override("Asia/Tokyo"):
        result = client.get(reverse("dashboard"))
    assert result.status_code == 200
    entry = re.search(r'data-row="unassigned".*?>(.*?)</a>', result.text, re.S)[1]
    assert "6 minutes ago" in " ".join(unescape(strip_tags(entry)).split())
    sheet = result.text.split('id="dashboard-definitions"', 1)[1]
    labels = dict(times(sheet))
    for instant in (begin, end):
        local = instant.astimezone(ZoneInfo(settings.TIME_ZONE))
        visible = labels[local.isoformat()]
        assert local.strftime("%Y-%m-%d %H:%M") in visible
        if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
            # A bare local time identifies two possible instants during the autumn transition.
            choices = (
                local.tzname(),
                local.strftime("%z"),
                local.isoformat()[-6:],
                "second" if local.fold else "first",
            )
            assert any(choice in visible for choice in choices), (
                f"Definitions shows {visible.strip()!r} without distinguishing the repeated hour"
            )
