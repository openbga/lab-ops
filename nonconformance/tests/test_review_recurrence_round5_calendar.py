"""Calendar dates on rows from different watches, and at a natural cutoff."""

import json
import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from nonconformance import recurrence
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import (
    AREA,
    at,
    correct,
    decide,
    marks_of,
    other_world,
    raise_nc,
    watched,
)
from nonconformance.tests.test_recurrence_round1_fixes import main
from nonconformance.tests.test_review_recurrence_round2_pages import shown_interval

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


@pytest.fixture
def two_watches(ctx):
    start = datetime(2027, 6, 4, 18, tzinfo=UTC)
    marking = datetime(2027, 6, 5, 5, tzinfo=UTC)
    with override_settings(TIME_ZONE="America/New_York"), at(start):
        watched(ctx, days=5)
    with override_settings(TIME_ZONE="America/Los_Angeles"), at(start + timedelta(minutes=5)):
        second = other_world(ctx)
        watched(second, days=5)
    with at(start + timedelta(minutes=15)):
        nc = raise_nc(ctx.tech, area="Shipping")
        assert not marks_of(nc)
    with at(marking):
        correct(ctx, nc, area=AREA)
    marks = sorted(marks_of(nc), key=lambda mark: mark.watch_id)
    assert len(marks) == 2
    assert [mark.marked_at for mark in marks] == [marking, marking]
    return nc, marks


def mark_table(response, surface):
    assert response.status_code == 200
    pattern = (
        r'<table\b[^>]*data-vr-grid="nonconformance\.recurrences"[^>]*>(.*?)</table>'
        if surface == "recurrence-list"
        else r'<table\b[^>]*aria-labelledby="recurrence-heading"[^>]*>(.*?)</table>'
    )
    return re.search(pattern, main(response), re.S).group(1)


def row_for(table, number):
    [row] = [row for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.S) if number in row]
    return row


def times(row):
    return re.findall(r'<time\b[^>]*datetime="([^"]+)"[^>]*>([^<]+)</time>', row)


@pytest.mark.parametrize("surface", ["recurrence-list", "detail"])
def test_readers_can_tell_why_one_correction_has_two_marked_dates(
    client, ctx, two_watches, surface
):
    nc, marks = two_watches
    client.force_login(ctx.lead)
    url = reverse(f"nonconformance:{surface}", args=[nc.pk] if surface == "detail" else [])
    with override_settings(TIME_ZONE="UTC"):
        page = client.get(url, {"q": nc.number} if surface == "recurrence-list" else {})
    table = mark_table(page, surface)
    shown = []
    for mark in marks:
        [(instant, day)] = times(row_for(table, mark.watch.capa.number))
        assert datetime.fromisoformat(instant) == mark.marked_at
        assert day == mark.marked_at.astimezone(mark.watch.laboratory_zone).date().isoformat()
        shown.append(day)
    assert shown == ["2027-06-05", "2027-06-04"]

    # Both dates are correct. A reader needs the interpretation in the panel, column or help.
    guide = page.context["page_documentation"]
    if surface == "detail":
        content = main(page).split('id="recurrence-heading"', 1)[1].split("</section>", 1)[0]
        guide = next(
            section for section in guide["sections"] if section["title"] == "Possible recurrence"
        )
    else:
        content = main(page)
    accessible = " ".join(re.findall(r'(?:aria-label|title)="([^"]+)"', content))
    guidance = " ".join((strip_tags(content), accessible, json.dumps(guide))).lower()
    assert re.search(
        r"zone|watch.s (?:local |laboratory )?(?:day|calendar)|days as the watch|"
        r"eastern|pacific|new[ _]york|los[ _]angeles|\b(?:edt|pdt|gmt|utc)\b|[+−-]0[47]:00",
        guidance,
    ), (
        f"One correction, {shown[0]} and {shown[1]} in the Marked rows; "
        "neither the table nor its help identifies the calendar used for each row."
    )


def test_filtering_one_decision_keeps_each_mark_and_decision_in_its_own_zone(
    client, ctx, two_watches
):
    nc, (east, west) = two_watches
    decided = datetime(2027, 6, 6, 5, 15, tzinfo=UTC)
    with at(decided):
        decide(ctx, mark=west, actor=ctx.lead, note="Reviewed the receiving correction.")
    client.force_login(ctx.lead)
    with override_settings(TIME_ZONE="Asia/Tokyo"):
        listing = reverse("nonconformance:recurrence-list")
        for view, included, excluded in (("decided", west, east), ("", east, west)):
            page = client.get(listing, {"q": nc.number, "show": view})
            table = mark_table(page, "recurrence-list")
            assert included.watch.capa.number in table and excluded.watch.capa.number not in table
            [(instant, day)] = times(row_for(table, included.watch.capa.number))
            assert datetime.fromisoformat(instant) == included.marked_at
            assert (
                day
                == included.marked_at.astimezone(included.watch.laboratory_zone).date().isoformat()
            )
        nc_page = client.get(reverse("nonconformance:detail", args=[nc.pk]))
        west_row = row_for(mark_table(nc_page, "detail"), west.watch.capa.number)
        capa_page = client.get(reverse("nonconformance:capa-detail", args=[west.watch.capa_id]))
        capa_row = row_for(mark_table(capa_page, "capa-detail"), nc.number)
        for row in (west_row, capa_row):
            instant, day = times(row)[-1]
            assert datetime.fromisoformat(instant) == decided and day == "2027-06-05"
            assert "Reviewed the receiving correction." in row


@pytest.mark.parametrize(
    ("zone", "start", "covered_day"),
    [
        ("Pacific/Apia", datetime(2011, 12, 29, 19, tzinfo=UTC), date(2011, 12, 29)),
        ("Pacific/Apia", datetime(2011, 12, 28, 19, tzinfo=UTC), date(2011, 12, 29)),
        ("America/Havana", datetime(2025, 10, 31, 17, tzinfo=UTC), date(2025, 11, 1)),
    ],
    ids=["skipped-last-day", "skipped-next-day", "repeated-midnight"],
)
def test_natural_last_day_in_history_matches_the_watch_and_its_last_mark(
    client, ctx, zone, start, covered_day
):
    with override_settings(TIME_ZONE=zone):
        with at(start - timedelta(minutes=10)):
            world = other_world(ctx)
            watched(world, days=1, when=start)
        end = world.watch.ends_at
        last = end - timedelta(microseconds=1)
        with at(last):
            [mark] = marks_of(raise_nc(ctx.tech))
        with at(end):
            assert not marks_of(raise_nc(ctx.tech))
        assert recurrence.in_force(world.watch, last) and not recurrence.in_force(world.watch, end)
        assert mark.marked_at.astimezone(ZoneInfo(zone)).date() == covered_day
        client.force_login(ctx.lead)
        first, final = shown_interval(client, world)
        assert first == start.astimezone(ZoneInfo(zone)).date().isoformat()
        assert final == covered_day.isoformat()
        detail = client.get(reverse("nonconformance:capa-detail", args=[world.capa.pk]))
    timeline = main(detail).split('id="history-heading"', 1)[1]
    entry = next(item for item in timeline.split("</li>") if "Recurrence watch started" in item)
    [description] = [
        event["detail"]
        for event in detail.context["history"]
        if event["title"] == "Recurrence watch started"
    ]
    assert description and description in strip_tags(entry)
    assert final in description, (
        f"History shows {description!r}; watch panel and last marked instant say {final}."
    )
