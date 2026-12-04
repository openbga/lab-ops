"""Neighbour checks of the round 4 fixes of the recurrence watch: the settings view binding every
POST, the zone mark rows are drawn in, `ended_on()` and the decision help. All data is
synthetic."""

# ruff: noqa: F811
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from nonconformance import capa_services
from nonconformance.models import RecurrenceWatch
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    ZONE,
    at,
    local,
    marks_of,
    raise_nc,
    set_days,
    watched,
)
from nonconformance.tests.test_recurrence_round1_fixes import SETTINGS, plain
from nonconformance.tests.test_recurrence_round2_fixes import closed_on

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize


# ------------------------------------------------------------------------------ A. settings


def test_an_empty_post_by_a_supervisor_is_refused_as_stale_with_the_form_drawn(client, ctx):
    set_days(ctx, 30)
    client.force_login(ctx.lead)
    response = client.post(reverse(SETTINGS), {})
    assert response.status_code == 200
    page = response.content.decode()
    assert "changed after you opened" in page
    assert response.context["form"]["recurrence_watch_days"].value() == "30"
    assert capa_services.current_settings().revision == 2


def test_an_empty_post_by_a_technician_is_refused(client, ctx):
    set_days(ctx, 30)
    client.force_login(ctx.tech)
    assert client.post(reverse(SETTINGS), {}).status_code == 403
    assert capa_services.current_settings().recurrence_watch_days == 30


def test_a_get_still_draws_the_current_period_unbound(client, ctx):
    set_days(ctx, 45)
    client.force_login(ctx.lead)
    response = client.get(reverse(SETTINGS))
    assert response.status_code == 200
    assert not response.context["form"].is_bound
    assert response.context["form"]["recurrence_watch_days"].value() == 45


# ------------------------------------------------------------------------------ B. mark rows


def test_mark_rows_keep_the_watchs_zone_after_a_zone_change(client, ctx):
    day = timezone.localdate() - timedelta(days=1)
    watched(ctx, days=3, when=local(day, 0, 5))
    with at(local(day, 0, 10)):
        nc = raise_nc(ctx.tech)
    [mark] = marks_of(nc)
    shown = day.isoformat()
    client.force_login(ctx.lead)
    urls = {
        "capa": reverse("nonconformance:capa-detail", args=[ctx.capa.pk]),
        "nc": reverse("nonconformance:detail", args=[nc.pk]),
        "list": reverse("nonconformance:recurrence-list"),
        "form": reverse("nonconformance:recurrence-decision", args=[mark.pk]),
    }

    def read():
        pages = {name: plain(client.get(url)) for name, url in urls.items()}
        return pages

    for zone in (None, "America/Los_Angeles", "Pacific/Auckland"):
        if zone is None:
            pages = read()
        else:
            with override_settings(TIME_ZONE=zone):
                pages = read()
        assert f"Raised {shown}" in pages["capa"], zone
        assert f"Marked {shown}" in pages["nc"], zone
        assert f"{nc.number}" in pages["list"] and shown in pages["list"], zone
        assert f"raised {shown}, marked {shown}" in pages["form"], zone
        assert closed_on(client.get(urls["form"]).content.decode()) == shown


# ------------------------------------------------------------------------------ C. ended_on


def memory_watch(zone, *, ended_after=None):
    """A watch closed 15 minutes before the end of a day in New York, three days long."""
    day = date(2031, 7, 10)
    started = local(day, 23, 30)
    ends_at = datetime.combine(day + timedelta(days=4), time.min, tzinfo=ZONE)
    return RecurrenceWatch(
        zone=zone,
        started_at=started,
        ends_on=day + timedelta(days=3),
        ends_at=ends_at,
        ended_at=None if ended_after is None else started + ended_after,
    )


def test_a_readable_stored_zone_gives_ends_on_whatever_the_laboratory_zone_is():
    for current in ("Pacific/Auckland", "America/Los_Angeles", "UTC"):
        with override_settings(TIME_ZONE=current):
            watch = memory_watch("America/New_York")
            assert watch.ended_on() == watch.ends_on
            assert watch.started_on == date(2031, 7, 10)


@names("stored", ["", "Unknown/Synthetic_Lab", "   "])
@names("current", ["Pacific/Auckland", "America/Los_Angeles", "UTC", "America/New_York"])
@names("after", [None, timedelta(minutes=15), timedelta(0), timedelta(days=2)])
def test_an_unreadable_stored_zone_never_ends_before_it_starts(stored, current, after):
    with override_settings(TIME_ZONE=current):
        watch = memory_watch(stored, ended_after=after)
        assert watch.started_on <= watch.ended_on()


def test_an_unreadable_stored_zone_reads_the_natural_end_in_the_current_zone():
    with override_settings(TIME_ZONE="Pacific/Auckland"):
        watch = memory_watch("Unknown/Synthetic_Lab")
        assert watch.ended_on() == date(2031, 7, 14)  # NY 23:59:59 on the 13th is the 14th there


# ------------------------------------------------------------------------------ D. the help

HELP = Path(__file__).resolve().parents[2] / "docs/pages/nonconformance/recurrence-decision.json"


def test_the_help_names_investigating_for_a_plan_never_approved():
    page = json.loads(HELP.read_text())
    [task] = [t for t in page["tasks"] if t["title"] == "Act on a recurrence"]
    steps = " ".join(task["steps"])
    assert "Investigating if its plan was never approved, otherwise Implementing" in steps
    assert "Reopen CAPA" in steps and "Start a CAPA" in steps
