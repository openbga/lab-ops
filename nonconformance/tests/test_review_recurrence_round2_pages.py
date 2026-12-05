"""Recurrence history as read and edited through the operator's pages. Synthetic records only."""

import re
from datetime import UTC, datetime

import pytest
from django.test import override_settings
from django.urls import reverse

from nonconformance import capa_services
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import (
    AREA,
    at,
    correct,
    marks_of,
    raise_nc,
    reopen,
    set_days,
    watched,
)
from nonconformance.tests.test_recurrence_round1_fixes import decision_page, plain, post_settings
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


def test_retry_of_a_form_from_before_the_upgrade_preserves_the_period(client, ctx):
    set_days(ctx, 45)
    client.force_login(ctx.lead)
    rejected = post_settings(client, risk_levels="High\nHIGH")
    retry = PostedControls(rejected).values
    assert retry["risk_levels"] == "High\nHIGH"
    retry["risk_levels"] = "High\nLow"
    assert client.post(reverse("nonconformance:capa-settings"), retry).status_code == 302
    saved = capa_services.current_settings()
    assert saved.risk_levels == ["High", "Low"]
    assert saved.recurrence_watch_days == 45


def shown_interval(client, world):
    response = client.get(reverse("nonconformance:capa-detail", args=[world.capa.pk]))
    assert response.status_code == 200
    match = re.search(
        r"from closing [^ ]+ on (\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d)", plain(response)
    )
    assert match, "Watch interval missing from CAPA detail"
    return match.groups()


@pytest.mark.parametrize("early", [False, True], ids=["natural-end", "reopened-at-midnight"])
def test_the_watch_panel_keeps_the_closing_zones_calendar_days(client, ctx, early):
    with override_settings(TIME_ZONE="Pacific/Pago_Pago"):
        watched(ctx, days=1, when=datetime(2027, 5, 2, 10, 30, tzinfo=UTC))
        if early:
            with at(datetime(2027, 5, 2, 11, tzinfo=UTC)):
                reopen(ctx)
        with at(datetime(2027, 5, 5, 12, tzinfo=UTC)):
            client.force_login(ctx.tech)
            original = shown_interval(client, ctx)
        assert original == ("2027-05-01", "2027-05-01" if early else "2027-05-02")
    with (
        override_settings(TIME_ZONE="Pacific/Kiritimati"),
        at(datetime(2027, 5, 5, 12, tzinfo=UTC)),
    ):
        assert shown_interval(client, ctx) == original


def test_nc_panel_describes_a_match_first_made_by_a_correction(client, ctx):
    watched(ctx)
    nc = raise_nc(ctx.tech, area="Shipping", source="audit")
    assert not marks_of(nc)
    correct(ctx, nc, area=AREA, source="internal")
    [mark] = marks_of(nc)
    assert mark.area == AREA and mark.source == "internal"
    client.force_login(ctx.tech)
    page = plain(client.get(reverse("nonconformance:detail", args=[nc.pk])))
    assert (
        "It was raised during the recurrence watch of a closed CAPA, with the same area and source"
        not in page
    )


@pytest.mark.parametrize("reopened", [False, True], ids=["closed-capa", "reopened-capa"])
def test_decision_next_steps_respect_a_closed_nonconformance(client, ctx, reopened):
    watched(ctx)
    nc = capa.ready_nc(ctx)
    correct(ctx, nc, area=AREA)
    [mark] = marks_of(nc)
    capa.no_capa(ctx, nc)
    assert capa.close_nc(ctx, nc).is_closed
    if reopened:
        reopen(ctx)
    page = decision_page(client, ctx.lead, mark)
    assert f"CAPA can be started from {nc.number}" not in page


def test_decision_next_steps_respect_a_frozen_plan(client, ctx):
    watched(ctx)
    [mark] = marks_of(raise_nc(ctx.tech))
    reopen(ctx)
    frozen = capa.status(ctx, "effectiveness_check")
    assert capa_services.plan_refusal(frozen)
    page = decision_page(client, ctx.lead, mark)
    assert (
        f"{frozen.number} is open again: its owner or a supervisor can change its plan" not in page
    )


def test_close_help_explains_the_period_signed_when_no_pair_exists(client, ctx):
    from nonconformance.tests.test_recurrence import prepare

    set_days(ctx, 23)
    prepare(ctx, ("", "internal"))
    client.force_login(ctx.lead2)
    response = client.get(reverse("nonconformance:capa-close", args=[ctx.capa.pk]))
    assert "the laboratory's period was 23 days" in plain(response)
    guide = response.context["page_documentation"]
    field_help = next(
        field["description"]
        for section in guide["sections"]
        for field in section.get("items", [])
        if field["label"] == "Recurrence watch"
    )
    assert "or None: no linked nonconformance has an area" not in field_help


def test_help_accounts_for_the_unnamed_end_recorded_by_the_previous_release(client, ctx):
    from nonconformance.tests.test_recurrence import fresh
    from nonconformance.tests.test_recurrence_round1_fixes import raw_reopen

    watched(ctx)
    raw_reopen(ctx.capa)
    ended = fresh(ctx.watch)
    assert ended.ended_at and ended.ended_by_id is None
    client.force_login(ctx.tech)
    response = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
    assert "Ended when it was reopened" in plain(response)
    section = next(
        s
        for s in response.context["page_documentation"]["sections"]
        if s["title"] == "Recurrence watch"
    )
    assert "when the reopening ended it, when and by whom, followed" not in " ".join(
        section["paragraphs"]
    )


def test_early_end_keeps_its_day_after_a_one_hour_zone_change(client, ctx):
    with override_settings(TIME_ZONE="America/New_York"):
        watched(ctx, days=10, when=datetime(2027, 10, 1, 16, tzinfo=UTC))
        with at(datetime(2027, 10, 3, 4, 30, tzinfo=UTC)):
            reopen(ctx)  # October 3 at 00:30 in the laboratory
        with at(datetime(2027, 10, 4, 12, tzinfo=UTC)):
            client.force_login(ctx.tech)
            original = shown_interval(client, ctx)
        assert original == ("2027-10-01", "2027-10-03")
    with override_settings(TIME_ZONE="America/Chicago"), at(datetime(2027, 10, 4, 12, tzinfo=UTC)):
        assert shown_interval(client, ctx) == original
