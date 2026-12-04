"""Read the watch and its marked record through the same pages the operator uses."""

import re
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from nonconformance import recurrence
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import at, fresh, marks_of, raise_nc, reopen, watched
from nonconformance.tests.test_recurrence_round1_fixes import main, plain
from nonconformance.tests.test_review_recurrence_round2_pages import shown_interval

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("early", [False, True], ids=["natural-end", "early-end"])
@pytest.mark.parametrize("readable", [True, False], ids=["zone-available", "zone-unavailable"])
def test_displayed_interval_contains_the_mark_when_the_closing_zone_is_unavailable(
    client, ctx, early, readable
):
    closing_zone = "Pacific/Samoa"
    started = datetime(2027, 5, 2, 10, 30, tzinfo=UTC)
    raised = started + timedelta(minutes=5)
    with override_settings(TIME_ZONE=closing_zone):
        watched(ctx, days=1, when=started)
        with at(raised):
            [mark] = marks_of(raise_nc(ctx.tech))
        if early:
            with at(started + timedelta(minutes=15)):
                reopen(ctx)

    def resolve(key):
        if not readable and key == closing_zone:
            raise ZoneInfoNotFoundError(key)
        return ZoneInfo(key)

    client.force_login(ctx.lead)
    with (
        override_settings(TIME_ZONE="Pacific/Kiritimati"),
        timezone.override("UTC"),
        patch("nonconformance.models.ZoneInfo", side_effect=resolve),
    ):
        watch = fresh(ctx.watch)
        assert watch.zone == closing_zone and recurrence.in_force(watch, raised)
        expected_zone = closing_zone if readable else "Pacific/Kiritimati"
        assert watch.laboratory_zone.key == expected_zone
        first, last = shown_interval(client, ctx)
        form = plain(client.get(reverse("nonconformance:recurrence-decision", args=[mark.pk])))
    raised_day = re.search(r"raised (\d{4}-\d{2}-\d{2}), marked", form).group(1)
    assert first <= raised_day <= last, (
        f"CAPA shows {first} to {last}; its matching record was raised {raised_day}"
    )


def test_the_capa_panel_explains_a_raised_date_outside_the_watch_it_lists(client, ctx):
    started = datetime(2026, 11, 1, 4, 5, tzinfo=UTC)
    with override_settings(TIME_ZONE="America/New_York"):
        watched(ctx, when=started)
        with at(started + timedelta(minutes=5)):
            [mark] = marks_of(raise_nc(ctx.tech))
    client.force_login(ctx.lead)
    with override_settings(TIME_ZONE="America/Los_Angeles"):
        detail = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
        form = plain(client.get(reverse("nonconformance:recurrence-decision", args=[mark.pk])))
    panel = main(detail).split('id="recurrence-heading"', 1)[1].split("</section>", 1)[0]
    panel = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", panel))
    first = re.search(r"from closing \d+ on (\d{4}-\d{2}-\d{2})", panel).group(1)
    row_day = re.search(r"Raised (\d{4}-\d{2}-\d{2})", panel).group(1)
    form_day = re.search(r"raised (\d{4}-\d{2}-\d{2}), marked", form).group(1)
    if row_day < first and row_day != form_day:
        assert re.search(
            r"time ?zone|local time|laboratory.time|Pacific|Eastern|UTC|GMT|America/", panel, re.I
        ), f"Watch begins {first}; panel says Raised {row_day}; form says raised {form_day}."


@pytest.mark.parametrize("fold", [0, 1], ids=["daylight-time", "standard-time"])
def test_reopening_in_the_repeated_hour_preserves_its_offset_in_the_page(client, ctx, fold):
    zone = ZoneInfo("America/New_York")
    ending = datetime(2026, 11, 1, 1, 20, tzinfo=zone, fold=fold)
    with override_settings(TIME_ZONE=zone.key):
        watched(ctx, when=datetime(2026, 10, 31, 16, tzinfo=UTC))
        with at(ending.astimezone(UTC)):
            reopen(ctx)
    client.force_login(ctx.lead)
    with override_settings(TIME_ZONE="Pacific/Honolulu"):
        page = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
    assert f'ended <time datetime="{ending.isoformat()}">2026-11-01 01:20</time>' in main(page)
