"""Neighbour checks of the round 5 fixes of the recurrence watch: the end of a watch computed in
UTC, the decision form binding every POST and the help's words on the time zone. All data is
synthetic."""

# ruff: noqa: F811
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings
from django.urls import reverse

from core.models import AuditEvent
from nonconformance import capa_services, recurrence
from nonconformance.models import RecurrenceWatch
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    marks_of,
    raise_nc,
    watched,
)

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize
ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------------------ A. ends_at


def close_in(ctx, zone, moment, days):
    """Close under `zone` at `moment`; the watch as created in memory and as reloaded."""
    made = []
    real = recurrence.start_watch

    def keep(**kwargs):
        made.append(real(**kwargs))
        return made[-1]

    with override_settings(TIME_ZONE=zone):
        with mock.patch.object(capa_services.recurrence, "start_watch", side_effect=keep):
            watched(ctx, days=days, when=moment)
    [created] = made
    return created, RecurrenceWatch.objects.get(pk=created.pk)


def assert_edges(watch):
    one = timedelta(microseconds=1)
    assert recurrence.in_force(watch, watch.ends_at - one) is True
    assert recurrence.in_force(watch, watch.ends_at) is False


def test_a_last_day_the_calendar_skips_is_not_named(ctx):
    moment = datetime(2011, 12, 29, 12, tzinfo=ZoneInfo("Pacific/Apia"))
    created, reloaded = close_in(ctx, "Pacific/Apia", moment, 1)
    for watch in (created, reloaded):
        assert watch.ends_on == date(2011, 12, 29)  # 30 December 2011 did not exist in Samoa
        assert watch.ends_at.utcoffset() == timedelta(0)
        assert_edges(watch)
    event = AuditEvent.objects.get(action="capa.recurrence_watch_started")
    assert event.after["ends_on"] == reloaded.ends_on.isoformat() == "2011-12-29"


@names(
    "closing_day",
    [date(2027, 3, 13), date(2027, 3, 14), date(2027, 11, 6), date(2027, 11, 7)],
    ids=["day before spring-forward", "spring-forward", "day before fall-back", "fall-back"],
)
@names("days", [1, 3])
def test_across_a_clock_change_the_last_day_is_the_closing_day_plus_the_period(
    ctx, closing_day, days
):
    zone = ZoneInfo("America/New_York")
    moment = datetime.combine(closing_day, time(12), tzinfo=zone)
    created, reloaded = close_in(ctx, "America/New_York", moment, days)
    for watch in (created, reloaded):
        assert watch.ends_on == closing_day + timedelta(days=days)
        assert watch.ends_at.utcoffset() == timedelta(0)
        assert watch.ends_at == datetime.combine(
            watch.ends_on + timedelta(days=1), time.min, tzinfo=zone
        )
        assert_edges(watch)
    event = AuditEvent.objects.get(action="capa.recurrence_watch_started")
    assert event.after["ends_on"] == reloaded.ends_on.isoformat()


# ------------------------------------------------------------------------------ B. the form


def decide_url(mark):
    return reverse("nonconformance:recurrence-decision", args=[mark.pk])


@pytest.fixture
def marked(ctx):
    watched(ctx)
    [ctx.mark] = marks_of(raise_nc(ctx.tech))
    return ctx


def test_an_empty_post_by_the_owner_shows_both_errors_and_records_nothing(client, marked):
    client.force_login(marked.agent)
    response = client.post(decide_url(marked.mark), {})
    assert response.status_code == 200
    errors = response.context["form"].errors
    assert "decision" in errors and "note" in errors
    marked.mark.refresh_from_db()
    assert marked.mark.is_waiting and marked.mark.revision == 1
    assert not AuditEvent.objects.filter(action__endswith="recurrence_decided").exists()


def test_an_empty_post_by_someone_else_is_refused(client, marked):
    client.force_login(marked.tech)
    assert client.post(decide_url(marked.mark), {}).status_code == 403
    client.force_login(marked.helper)
    assert client.post(decide_url(marked.mark), {}).status_code == 403
    marked.mark.refresh_from_db()
    assert marked.mark.is_waiting


def test_an_empty_post_on_a_decided_mark_is_met_with_the_reason(client, marked):
    recurrence.decide(
        actor=marked.agent,
        mark=marked.mark,
        expected_revision=1,
        decision="recurrence",
        note="Same step again.",
    )
    for user in (marked.agent, marked.lead):
        client.force_login(user)
        # a GET returns to the CAPA's page with the reason; a POST (empty or not) draws the form
        # again with the same reason, and records nothing
        opened = client.get(decide_url(marked.mark))
        assert opened.status_code == 302
        assert opened["Location"] == reverse("nonconformance:capa-detail", args=[marked.capa.pk])
        assert recurrence.DECIDED in [str(m) for m in opened.wsgi_request._messages]
        posted = client.post(decide_url(marked.mark), {})
        assert posted.status_code == 200 and recurrence.DECIDED in posted.content.decode()
    marked.mark.refresh_from_db()
    assert marked.mark.decision == "recurrence" and marked.mark.revision == 2


# ------------------------------------------------------------------------------ C. the help


def words(path):
    return json.dumps(json.loads((ROOT / path).read_text()))


def test_the_help_and_the_panel_name_the_zone_of_the_closing():
    listing = words("docs/pages/nonconformance/recurrence-list.json")
    assert "time zone as it was when that row's CAPA closed" in listing
    detail = words("docs/pages/nonconformance/detail.json")
    assert "time zone as it was when that row's CAPA closed" in detail
    assert "Possible recurrence" in detail
    template = (
        ROOT / "nonconformance/templates/nonconformance/nonconformance_detail.html"
    ).read_text()
    assert "time zone as it was when that row's CAPA closed" in template


def test_the_panel_on_the_page_says_it(client, marked):
    from nonconformance.tests.test_recurrence_round1_fixes import plain

    client.force_login(marked.lead)
    text = plain(client.get(reverse("nonconformance:detail", args=[marked.mark.nonconformance_id])))
    assert "time zone as it was when that row's CAPA closed" in text
