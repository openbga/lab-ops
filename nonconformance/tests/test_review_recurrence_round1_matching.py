"""Synthetic checks for the calendar, the match at raising, and what a closing signs."""

# ruff: noqa: F811
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from core import signoffs
from core.models import SignOffMeaning
from nonconformance import capa_selectors, capa_services
from nonconformance.models import CapaClosing, RecurrenceWatch
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    at,
    check,
    close,
    correct,
    cur,
    legacy_facts,
    marks_of,
    other_world,
    prepare,
    raise_nc,
    reopen,
    set_days,
    sign_facts,
    status,
    watched,
)

pytestmark = pytest.mark.django_db


@override_settings(TIME_ZONE="America/New_York")
@pytest.mark.parametrize(
    ("closing", "last_day", "next_midnight"),
    [
        (
            datetime(2027, 3, 13, 21, tzinfo=UTC),
            date(2027, 3, 14),
            datetime(2027, 3, 15, 4, tzinfo=UTC),
        ),
        (
            datetime(2027, 11, 6, 21, tzinfo=UTC),
            date(2027, 11, 7),
            datetime(2027, 11, 8, 5, tzinfo=UTC),
        ),
    ],
    ids=["spring-forward", "fall-back"],
)
def test_watch_includes_the_whole_last_laboratory_day_across_dst(
    ctx, closing, last_day, next_midnight
):
    with timezone.override("Pacific/Auckland"):
        watched(ctx, days=1, when=closing)
        assert ctx.watch.ends_on == last_day
        with at(next_midnight - timedelta(microseconds=1)):
            inside = raise_nc(ctx.tech)
        with at(next_midnight):
            outside = raise_nc(ctx.tech)
    assert [row.watch_id for row in marks_of(inside)] == [ctx.watch.pk]
    assert not marks_of(outside)


@override_settings(TIME_ZONE="America/New_York")
@pytest.mark.parametrize(
    ("new_zone", "raised_at", "expected"),
    [
        ("UTC", datetime(2027, 6, 9, 2, tzinfo=UTC), True),
        ("America/Los_Angeles", datetime(2027, 6, 9, 5, tzinfo=UTC), False),
    ],
    ids=["historical-match-lost", "historical-nonmatch-added"],
)
def test_correction_keeps_the_watch_in_force_when_the_record_was_raised(
    ctx, new_zone, raised_at, expected
):
    watched(ctx, days=1, when=datetime(2027, 6, 7, 16, tzinfo=UTC))
    assert ctx.watch.ends_on == date(2027, 6, 8)
    with at(raised_at):
        control = raise_nc(ctx.tech)
        missing_area = raise_nc(ctx.tech, area="")
    assert bool(marks_of(control)) is expected
    # After both zones have passed the last day, the deployment changes its TIME_ZONE.
    with override_settings(TIME_ZONE=new_zone), at(datetime(2027, 6, 14, 16, tzinfo=UTC)):
        correct(ctx, missing_area, area=control.area)
    assert bool(marks_of(missing_area)) is expected


def test_correction_distinguishes_each_signed_watch_after_reclosing(ctx):
    first_spelling = "Straße  Ａ"
    watched(
        ctx, days=12, specs=((first_spelling, "audit"), ("STRASSE A", "audit"), ("", "internal"))
    )
    first = ctx.watch
    before = raise_nc(ctx.tech, area="", source="audit")
    reopen(ctx)
    # A later closing sees a different classification of the same linked records.
    for nc in ctx.linked_ncs:
        correct(ctx, nc, area="Bench B", source="internal")
    gap = raise_nc(ctx.tech, area="", source="audit")
    set_days(ctx, 4)
    status(ctx, "effectiveness_check")
    check(ctx)
    close(ctx)
    second = RecurrenceWatch.objects.exclude(pk=first.pk).get()
    assert second.pairs == [{"area": "Bench B", "key": "bench b", "source": "internal"}]
    assert first.pairs == [{"area": first_spelling, "key": "strasse a", "source": "audit"}]
    current, previous = capa_selectors.closings(cur(ctx))
    assert [current.intact, previous.intact] == [True, True]
    assert current.signed["recurrence_watch"]["days"] == second.period_days == 4
    assert previous.signed["recurrence_watch"]["days"] == first.period_days == 12
    assert [(n["area"], n["source"]) for n in previous.signed["nonconformances"]] == [
        (first_spelling, "Audit finding"),
        ("STRASSE A", "Audit finding"),
        ("", "Found internally"),
    ]
    correct(ctx, before, area="STRASSE A")
    correct(ctx, gap, area="STRASSE A")
    after = raise_nc(ctx.tech, area="bench b", source="internal")
    wrong_source = raise_nc(ctx.tech, area="bench b", source="audit")
    assert [row.watch for row in marks_of(before)] == [first]
    assert not marks_of(gap)
    assert [row.watch for row in marks_of(after)] == [second]
    assert not marks_of(wrong_source)


def test_correction_adds_only_newly_matching_watches_and_keeps_the_original_mark(ctx):
    watched(ctx, specs=(("East", "audit"), ("West", "internal")))
    second = watched(other_world(ctx), specs=(("West", "audit"), ("", "internal")))
    raised = raise_nc(ctx.tech, area="East", source="audit")
    (original,) = marks_of(raised)
    assert original.watch == ctx.watch
    correct(ctx, raised, area="West")
    corrected = marks_of(raised)
    assert [(m.watch_id, m.area, m.source) for m in corrected] == [
        (ctx.watch.pk, "East", "audit"),
        (second.watch.pk, "West", "audit"),
    ]
    correct(ctx, raised, area="East")
    assert [m.pk for m in marks_of(raised)] == [m.pk for m in corrected]


def test_legacy_and_current_closings_on_one_capa_show_their_own_signed_facts(client, ctx):
    prepare(ctx, ("Old bench", "audit"))
    capa = cur(ctx)
    old_facts = legacy_facts(capa_services.closing_facts(capa))
    old_facts["closing"]["note"] = "Approved before watches existed."
    signature = signoffs.sign(
        signer=ctx.lead2,
        meaning=SignOffMeaning.APPROVED,
        record_type="nonconformance.capa",
        record_id=capa.pk,
        facts=old_facts,
    )
    CapaClosing.objects.create(capa=capa, number=1, sign_off_id=signature.pk)
    set_days(ctx, 12)
    correct(ctx, ctx.linked_ncs[0], area="New bench")
    close(ctx)
    current, previous = capa_selectors.closings(capa)
    assert current.intact and previous.intact
    client.force_login(ctx.lead)
    page = client.get(reverse("nonconformance:capa-detail", args=[capa.pk]))
    assert page.status_code == 200
    sections = re.findall(
        r"<summary>What was signed</summary>(.*?)</details>", page.content.decode(), re.S
    )
    closings = [strip_tags(section) for section in sections if "Signed closing" in section]
    assert len(closings) == 2
    assert "Recurrence watch" in closings[0] and "New bench" in closings[0]
    assert "Approved before watches existed." in closings[1]
    assert "Recurrence watch" not in closings[1] and "New bench" not in closings[1]


def test_closing_reader_rejects_watch_period_above_the_laboratory_limit(ctx):
    prepare(ctx, ("Bench", "audit"))
    capa = cur(ctx)
    facts = capa_services.closing_facts(capa)
    for allowed in (0, 1, 730):
        facts["recurrence_watch"]["days"] = allowed
        assert sign_facts(ctx, capa, facts)
    facts["recurrence_watch"]["days"] = 731
    assert not sign_facts(ctx, capa, facts), "A signed 731-day watch is displayed as intact"


@pytest.mark.parametrize("surface", ["before-signing", "signed-history"])
def test_the_closing_shows_the_period_it_signs_even_without_a_watchable_area(client, ctx, surface):
    set_days(ctx, 417)
    prepare(ctx, ("", "audit"))
    client.force_login(ctx.lead2)
    if surface == "before-signing":
        page = client.get(reverse("nonconformance:capa-close", args=[ctx.capa.pk]))
        signed = page.context["facts"]
    else:
        close(ctx)
        page = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
        [closing] = capa_selectors.closings(ctx.capa)
        assert closing.intact and not RecurrenceWatch.objects.exists()
        signed = closing.signed
    assert page.status_code == 200 and signed["recurrence_watch"] == {"days": 417}
    part = re.search(
        r"<h[24][^>]*>Recurrence watch</h[24]>(.*?)(?:</fieldset>|</details>)",
        page.content.decode(),
        re.S,
    )
    assert part is not None
    watch_text = " ".join(strip_tags(part.group(1)).split())
    assert "no linked nonconformance has an area" in watch_text
    assert "417" in watch_text, f"Signed 417 days, but the visible watch facts say {watch_text!r}"


@override_settings(TIME_ZONE="America/New_York")
def test_reopening_at_midnight_displays_the_last_day_actually_watched(client, ctx):
    watched(ctx, days=30, when=datetime(2027, 8, 3, 16, tzinfo=UTC))
    midnight = datetime(2027, 8, 5, 4, tzinfo=UTC)
    with at(midnight - timedelta(microseconds=1)):
        last = raise_nc(ctx.tech)
    with at(midnight):
        reopen(ctx)
        outside = raise_nc(ctx.tech)
    assert marks_of(last) and not marks_of(outside)
    client.force_login(ctx.tech)
    page = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
    assert page.status_code == 200
    last_date = re.search(
        r"Ended when it was reopened</strong>.*? to <time[^>]*>([^<]+)</time>",
        page.content.decode(),
        re.S,
    )
    assert last_date is not None
    assert last_date[1] == "2027-08-04"


def test_closing_reader_requires_a_source_on_each_signed_watch_pair(ctx):
    set_days(ctx, 30)
    prepare(ctx, ("Bench", "audit"))
    capa = cur(ctx)
    facts = capa_services.closing_facts(capa)
    assert sign_facts(ctx, capa, facts)
    facts["nonconformances"][0]["source"] = ""
    assert not sign_facts(ctx, capa, facts), (
        "A signed watched pair with no source is displayed as intact"
    )
