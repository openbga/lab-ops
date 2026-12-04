"""Neighbour checks of the round 6 fixes of the recurrence watch: the start of a laboratory day
where midnight is skipped or repeated, and the decision form with a blank revision. All data is
synthetic."""

# ruff: noqa: F811
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings
from django.urls import reverse

from core.models import AuditEvent
from nonconformance import recurrence
from nonconformance.models import RecurrenceWatch
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import marks_of, raise_nc, watched

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize
ONE = timedelta(microseconds=1)


def utc(*args):
    return datetime(*args, tzinfo=UTC)


def local_midnight(day, zone):
    return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)


# ------------------------------------------------------------------------------ A. start_of_day


@names(
    "zone, day",
    [
        ("UTC", date(2027, 6, 1)),
        ("America/New_York", date(2027, 6, 1)),
        ("America/New_York", date(2027, 3, 14)),  # spring forward at 02:00
        ("America/New_York", date(2027, 11, 7)),  # fall back at 02:00
        ("Pacific/Auckland", date(2027, 9, 26)),
    ],
)
def test_an_ordinary_day_starts_at_local_midnight(zone, day):
    zone = ZoneInfo(zone)
    start = recurrence.start_of_day(day, zone)
    assert start == local_midnight(day, zone) and start.utcoffset() == timedelta(0)
    assert start.astimezone(zone).date() == day
    assert (start - ONE).astimezone(zone).date() == day - timedelta(days=1)


@names(
    "zone, day, expected",
    [
        ("America/Toronto", date(1919, 3, 31), utc(1919, 3, 31, 4, 30)),
        ("America/Sao_Paulo", date(2018, 11, 4), utc(2018, 11, 4, 3, 0)),
    ],
)
def test_a_day_whose_midnight_was_skipped_starts_at_its_first_instant(zone, day, expected):
    zone = ZoneInfo(zone)
    start = recurrence.start_of_day(day, zone)
    assert start == expected
    assert start.astimezone(zone).date() == day
    assert (start - ONE).astimezone(zone).date() == day - timedelta(days=1)


def test_a_day_whose_midnight_happens_twice_starts_at_the_first_one():
    # Cuba put its clocks back from 01:00 to 00:00 on 2012-11-04: 00:00 to 01:00 happened twice.
    zone = ZoneInfo("America/Havana")
    start = recurrence.start_of_day(date(2012, 11, 4), zone)
    assert start == utc(2012, 11, 4, 4, 0)
    assert (start - ONE).astimezone(zone).date() == date(2012, 11, 3)
    second = datetime(2012, 11, 4, 0, 0, tzinfo=zone, fold=1).astimezone(UTC)
    assert second == start + timedelta(hours=1)


@names(
    "zone, skipped",
    [
        ("America/Toronto", date(1919, 3, 31)),
        ("America/Sao_Paulo", date(2018, 11, 4)),
    ],
)
def test_a_one_day_watch_closed_before_a_skipped_midnight_ends_with_that_day(ctx, zone, skipped):
    tz = ZoneInfo(zone)
    closing_day = skipped - timedelta(days=1)
    moment = datetime.combine(closing_day, time(12), tzinfo=tz)
    with override_settings(TIME_ZONE=zone):
        watched(ctx, days=1, when=moment)
    watch = RecurrenceWatch.objects.get(pk=ctx.watch.pk)
    assert watch.ends_on == skipped
    assert watch.ends_at == recurrence.start_of_day(skipped + timedelta(days=1), tz)
    assert watch.ends_at.utcoffset() == timedelta(0)
    event = AuditEvent.objects.get(action="capa.recurrence_watch_started")
    assert event.after["ends_on"] == skipped.isoformat()


# ------------------------------------------------------------------------------ B. the form


def decide_url(mark):
    return reverse("nonconformance:recurrence-decision", args=[mark.pk])


@pytest.fixture
def marked(ctx):
    watched(ctx)
    ctx.marks = [marks_of(raise_nc(ctx.tech))[0] for _ in range(3)]
    ctx.mark = ctx.marks[0]
    return ctx


DATA = {"decision": "recurrence", "note": "Same step failed again."}


def reload(mark):
    mark.refresh_from_db()
    return mark


def decided_events():
    return AuditEvent.objects.filter(action="capa.recurrence_decided").count()


@names("revision", [None, ""], ids=["missing", "blank"])
def test_a_blank_or_missing_revision_saves_once_with_this_readings_revision(
    client, marked, revision
):
    client.force_login(marked.agent)
    data = dict(DATA)
    if revision is not None:
        data["expected_revision"] = revision
    assert client.post(decide_url(marked.mark), data).status_code == 302
    row = reload(marked.mark)
    assert row.decision == "recurrence" and row.revision == 2 and decided_events() == 1
    again = client.post(decide_url(marked.mark), data)  # once only
    assert again.status_code == 200 and recurrence.DECIDED in again.content.decode()
    assert reload(marked.mark).revision == 2 and decided_events() == 1


def test_a_present_stale_revision_is_refused_with_the_typing_kept(client, marked):
    from nonconformance.models import PossibleRecurrence

    PossibleRecurrence.objects.filter(pk=marked.mark.pk).update(revision=2)
    client.force_login(marked.lead)
    response = client.post(
        decide_url(marked.mark), {**DATA, "note": "My typed note", "expected_revision": 1}
    )
    page = response.content.decode()
    assert response.status_code == 200 and "changed after you opened it" in page
    assert "My typed note" in page
    assert reload(marked.mark).is_waiting and decided_events() == 0


def test_an_empty_post_draws_the_form_with_the_marks_revision_and_it_can_be_completed(
    client, marked
):
    client.force_login(marked.agent)
    response = client.post(decide_url(marked.mark), {})
    assert response.status_code == 200
    form = response.context["form"]
    assert str(form["expected_revision"].value()) == str(marked.mark.revision)
    assert "decision" in form.errors and "note" in form.errors
    assert reload(marked.mark).is_waiting and decided_events() == 0
    data = {field.name: field.value() for field in form if field.value() is not None}
    data.update(DATA)
    assert client.post(decide_url(marked.mark), data).status_code == 302
    assert reload(marked.mark).decision == "recurrence" and decided_events() == 1


@names("data", [{}, DATA, {**DATA, "expected_revision": ""}], ids=["empty", "full", "blank"])
def test_on_a_decided_mark_the_reason_is_shown_and_nothing_is_recorded(client, marked, data):
    recurrence.decide(
        actor=marked.agent,
        mark=marked.mark,
        expected_revision=1,
        decision="not_recurrence",
        note="A different cause.",
    )
    events = decided_events()
    for user in (marked.agent, marked.lead):
        client.force_login(user)
        response = client.post(decide_url(marked.mark), data)
        assert response.status_code == 200 and recurrence.DECIDED in response.content.decode()
    row = reload(marked.mark)
    assert (row.decision, row.decision_note, row.revision) == (
        "not_recurrence",
        "A different cause.",
        2,
    )
    assert decided_events() == events


def test_a_whitespace_only_revision_is_treated_as_blank(client, marked):
    """Not a value the form sends; a browser-less client may. Saves once as a blank one does."""
    client.force_login(marked.agent)
    response = client.post(decide_url(marked.mark), {**DATA, "expected_revision": "   "})
    assert response.status_code == 302
    assert reload(marked.mark).decision == "recurrence"
