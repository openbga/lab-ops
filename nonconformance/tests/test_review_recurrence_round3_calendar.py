"""The same synthetic watch as seen by its matching query, its reader and its pages."""

import re
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, transaction
from django.test import override_settings
from django.urls import reverse

from nonconformance import recurrence
from nonconformance.models import RecurrenceWatch
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import (
    AREA,
    at,
    close,
    fresh,
    marks_of,
    prepare,
    raise_nc,
    reopen,
    set_days,
    watched,
)
from nonconformance.tests.test_recurrence_round1_fixes import plain
from nonconformance.tests.test_recurrence_round2_fixes import closed_on
from nonconformance.tests.test_review_recurrence_round2_pages import shown_interval

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


def during(zone, time):
    return time.astimezone(ZoneInfo(zone))


@pytest.mark.parametrize("surface", ["capa-detail", "recurrence-decision"])
def test_page_explains_a_calendar_date_that_precedes_the_closing(client, ctx, surface):
    zone = "America/New_York"
    started = datetime(2026, 11, 1, 4, 5, tzinfo=UTC)  # 00:05, the day the clocks fall back
    with override_settings(TIME_ZONE=zone):
        watched(ctx, when=started)
        with at(started + timedelta(minutes=5)):
            [mark] = marks_of(raise_nc(ctx.tech))
        with at(started + timedelta(minutes=10)):
            reopen(ctx)
    client.force_login(ctx.lead)
    with override_settings(TIME_ZONE="America/Los_Angeles"):
        obj = ctx.capa if surface == "capa-detail" else mark
        response = client.get(reverse(f"nonconformance:{surface}", args=[obj.pk]))
    assert response.status_code == 200
    text = plain(response)
    if surface == "capa-detail":
        row = re.search(r"from closing .*?for new nonconformances in", text).group()
        mixed = "on 2026-11-01" in row and "ended 2026-10-31" in row
    else:
        row = re.search(r"raised \d{4}-.*?which watches for nonconformances", text).group()
        mixed = "raised 2026-10-31" in row and "closed on 2026-11-01" in row
    assert not mixed or re.search(r"zone|UTC|GMT|Pacific|Eastern|America/|[+-]\d\d:\d\d", row), row


@pytest.mark.parametrize(
    ("zone", "end", "day"),
    [
        ("America/Havana", datetime(2025, 11, 2, 4, tzinfo=UTC), date(2025, 11, 1)),
        ("America/Havana", datetime(2025, 11, 2, 5, tzinfo=UTC), date(2025, 11, 2)),
        ("America/Havana", datetime(2025, 3, 9, 5, tzinfo=UTC), date(2025, 3, 8)),
        ("Australia/Lord_Howe", datetime(2026, 4, 4, 15, tzinfo=UTC), date(2026, 4, 5)),
    ],
    ids=["first-midnight", "second-midnight", "skipped-midnight", "half-hour-fold"],
)
def test_reopening_at_a_dst_transition_preserves_the_last_covered_day(client, ctx, zone, end, day):
    started = end - timedelta(days=1, hours=1)
    with override_settings(TIME_ZONE=zone):
        watched(ctx, days=4, when=started)
        with at(end - timedelta(microseconds=1)):
            [mark] = marks_of(raise_nc(ctx.tech))
        with at(end):
            reopen(ctx)
            outside = raise_nc(ctx.tech)
    assert not marks_of(outside)
    watch = fresh(ctx.watch)
    assert watch.ended_at == end and watch.ended_by_id == ctx.lead.pk
    client.force_login(ctx.lead)
    with override_settings(TIME_ZONE="Pacific/Kiritimati"):
        assert watch.ended_on() == day
        begin = during(zone, started).date().isoformat()
        assert shown_interval(client, ctx) == (begin, day.isoformat())
        form = client.get(reverse("nonconformance:recurrence-decision", args=[mark.pk]))
        assert closed_on(form.text) == begin


@pytest.mark.parametrize("boundary", ["start", "last-microsecond", "natural-end", "after-end"])
def test_service_and_database_preserve_the_exact_end_and_actor(ctx, boundary):
    with override_settings(TIME_ZONE="Australia/Lord_Howe"):
        watched(ctx, days=2, when=datetime(2026, 4, 3, 9, tzinfo=UTC))
    watch = ctx.watch
    end = {
        "start": watch.started_at,
        "last-microsecond": watch.ends_at - timedelta(microseconds=1),
        "natural-end": watch.ends_at,
        "after-end": watch.ends_at + timedelta(microseconds=1),
    }[boundary]
    with at(end):
        reopen(ctx)
        outside = raise_nc(ctx.tech)
    updated = fresh(watch)
    expected = (end, ctx.lead.pk) if end < watch.ends_at else (None, None)
    assert (updated.ended_at, updated.ended_by_id) == expected
    assert updated.started_on <= updated.ended_on() <= updated.ends_on
    assert not marks_of(outside)


@pytest.mark.parametrize("zone", ["", "Unknown/Synthetic_Lab"], ids=["blank", "unresolvable"])
def test_a_stored_zone_must_leave_the_capa_and_its_mark_readable(client, ctx, zone):
    # Keep all signed fields and the actual closing. Vary only the zone of the database insert.
    set_days(ctx, 3)
    prepare(ctx, (AREA, "internal"))
    insert = RecurrenceWatch.objects.create

    def insert_with_zone(**values):
        return insert(**{**values, "zone": zone})

    try:
        with (
            transaction.atomic(),
            patch.object(RecurrenceWatch.objects, "create", insert_with_zone),
        ):
            close(ctx)
    except DatabaseError:
        return
    [mark] = marks_of(raise_nc(ctx.tech))
    client.force_login(ctx.lead)
    client.raise_request_exception = False
    statuses = [
        client.get(reverse(f"nonconformance:{name}", args=[row.pk])).status_code
        for name, row in (("capa-detail", ctx.capa), ("recurrence-decision", mark))
    ]
    assert statuses == [200, 200], (
        f"An accepted immutable zone made both records unreadable: {statuses}"
    )


def test_reclosing_under_a_new_zone_keeps_both_generations_separate(client, ctx):
    first = datetime(2026, 4, 5, 3, 50, tzinfo=UTC)
    second = first + timedelta(minutes=30)
    with override_settings(TIME_ZONE="America/New_York"):
        watched(ctx, days=2, when=first)
        with at(first + timedelta(minutes=2)):
            [original] = marks_of(raise_nc(ctx.tech))
        with at(first + timedelta(minutes=5)):
            reopen(ctx)
    with override_settings(TIME_ZONE="Asia/Tokyo"):
        capa.status(ctx, "effectiveness_check")
        capa.check(ctx)
        with at(second):
            close(ctx)
        with at(second + timedelta(minutes=2)):
            [new] = marks_of(raise_nc(ctx.tech))
    old_watch, new_watch = fresh(original.watch), fresh(new.watch)
    assert (old_watch.zone, new_watch.zone) == ("America/New_York", "Asia/Tokyo")
    assert (
        old_watch.started_on,
        old_watch.ended_on(),
        new_watch.started_on,
        new_watch.ended_on(),
    ) == (
        date(2026, 4, 4),
        date(2026, 4, 4),
        date(2026, 4, 5),
        date(2026, 4, 7),
    )
    assert not recurrence.in_force(old_watch, second) and recurrence.in_force(new_watch, second)
    client.force_login(ctx.lead)
    with override_settings(TIME_ZONE="Pacific/Honolulu"):
        for mark, expected in ((original, "2026-04-04"), (new, "2026-04-05")):
            response = client.get(reverse("nonconformance:recurrence-decision", args=[mark.pk]))
            assert closed_on(response.text) == expected


def test_returning_a_first_plan_allows_changes_before_implementing(client, ctx):
    from nonconformance import capa_services
    from nonconformance.models import Capa
    from nonconformance.tests.test_recurrence import link

    # A carried-forward CAPA already in Effectiveness check without an approved plan.
    # The supported reopening destination for such a CAPA is Investigating.
    Capa.objects.filter(pk=ctx.capa.pk).update(status="effectiveness_check")
    set_days(ctx, 7)
    link(ctx, raise_nc(ctx.lead))
    capa.check(ctx)
    close(ctx)
    [mark] = marks_of(raise_nc(ctx.tech))
    assert reopen(ctx).status == "investigating"
    capa.investigate(ctx)
    capa.add(ctx)
    capa.submit(ctx)
    assert fresh(ctx.capa).status == "plan_approval"
    client.force_login(ctx.lead)
    response = client.get(reverse("nonconformance:recurrence-decision", args=[mark.pk]))
    returned = capa_services.return_plan(
        actor=ctx.agent,
        capa=ctx.capa,
        expected_revision=fresh(ctx.capa).revision,
        reason="Revise the first plan.",
    )
    assert returned.status == "investigating" and not capa_services.plan_refusal(returned)
    assert "its plan changes once it is back in Implementing" not in plain(response)
