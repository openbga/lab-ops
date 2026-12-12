"""Neighbour checks of the round 2 fixes of the recurrence watch: the settings form of the release
before, reversing migration 0010 beside the watches' lock and a reopening, the zone a watch keeps,
the constraint on an early end and the wording of the pages. All data is synthetic."""

# ruff: noqa: F811
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from nonconformance import capa_services, recurrence
from nonconformance.models import Capa, RecurrenceWatch
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    AREA,
    close,
    correct,
    cur,
    fresh,
    local,
    marks_of,
    prepare,
    raise_nc,
    refused,
    reopen,
    set_days,
    watched,
)
from nonconformance.tests.test_recurrence_round1_fixes import (
    SETTINGS,
    decision_page,
    plain,
    post_settings,
    raw_reopen,
)
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round1_upgrade import PREVIOUS, at_0010
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db


# ------------------------------------------------------------------------------ A. settings


def rendered(response):
    """What the page drew into its fields, as a browser would send them back."""
    form = response.context["form"]
    return {field.name: field.value() for field in form}


def test_a_refused_post_without_the_period_draws_it_and_the_next_post_keeps_it(client, ctx):
    set_days(ctx, 30)
    client.force_login(ctx.lead)
    refused_post = post_settings(client, risk_levels="Low\nLow")
    assert refused_post.status_code == 200
    assert refused_post.context["form"]["recurrence_watch_days"].value() == "30"
    assert 'value="30"' in refused_post.content.decode()
    data = rendered(refused_post)
    data["risk_levels"] = "Low\nHigh"
    assert client.post(reverse(SETTINGS), data).status_code == 302
    saved = capa_services.current_settings()
    assert saved.recurrence_watch_days == 30 and saved.risk_levels == ["Low", "High"]


def test_without_the_period_and_no_other_change_it_is_refused_as_unchanged(client, ctx):
    set_days(ctx, 30)
    client.force_login(ctx.lead)
    response = post_settings(client)
    assert response.status_code == 200
    assert "Change at least one entry" in response.content.decode()
    assert capa_services.current_settings().revision == 2


def test_without_the_period_at_a_stale_revision_nothing_changes(client, ctx):
    set_days(ctx, 30)
    client.force_login(ctx.lead)
    response = post_settings(client, expected_revision=1, risk_levels="Typed")
    assert response.status_code == 200
    assert "changed after you opened" in response.content.decode()
    saved = capa_services.current_settings()
    assert (saved.revision, saved.recurrence_watch_days, saved.risk_levels) == (2, 30, [])


def test_with_no_period_set_the_missing_field_stays_empty(client, ctx):
    client.force_login(ctx.lead)
    refused_post = post_settings(client, risk_levels="Low\nLow")
    assert refused_post.status_code == 200
    assert not refused_post.context["form"]["recurrence_watch_days"].value()
    assert post_settings(client, risk_levels="Low\nHigh").status_code == 302
    saved = capa_services.current_settings()
    assert saved.recurrence_watch_days is None and saved.risk_levels == ["Low", "High"]


# ------------------------------------------------------------------------------ B. reversal


@pytest.fixture
def leaves():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


def reverse_schema(errors):
    try:
        MigrationExecutor(connection).migrate(PREVIOUS)
    except DatabaseError as exc:
        errors["migration"] = exc.__cause__.sqlstate


@pytest.mark.django_db(transaction=True)
def test_the_reversal_waits_for_a_holder_of_the_watches_lock_and_then_finishes(ctx, leaves):
    errors = {}
    try:
        at_0010()
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                recurrence.hold_watches(exclusive=False)
                pid, worker = submit(pool, lambda: reverse_schema(errors))
                assert wait_until_finished_or_blocked(pid, worker) == "blocked"
            worker.result(timeout=20)
        assert not errors, errors
        assert RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert RecurrenceWatch._meta.db_table in connection.introspection.table_names()


@pytest.mark.django_db(transaction=True)
def test_the_reversal_waits_for_a_reopening_in_flight_and_both_finish(ctx, leaves):
    prepare(ctx, (AREA, "internal"), legacy=True)
    close(ctx)  # no period: no watch, so the reversal is eligible
    assert not RecurrenceWatch.objects.exists()
    errors = {}
    try:
        at_0010()
        with ThreadPoolExecutor(1) as pool:
            try:
                with transaction.atomic():
                    Capa.objects.select_for_update().get(pk=ctx.capa.pk)
                    pid, worker = submit(pool, lambda: reverse_schema(errors))
                    assert wait_until_finished_or_blocked(pid, worker) == "blocked"
                    raw_reopen(ctx.capa)  # fires the trigger
            except DatabaseError as exc:
                errors["reopening"] = exc.__cause__.sqlstate
            worker.result(timeout=20)
        assert not errors, errors
        assert RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
        assert not fresh(ctx.capa).is_closed
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db(transaction=True)
def test_the_reversal_beside_a_status_change_between_open_statuses_both_finish(ctx, leaves):
    errors = {}
    try:
        at_0010()
        with ThreadPoolExecutor(1) as pool:
            try:
                with transaction.atomic():
                    Capa.objects.select_for_update().get(pk=ctx.capa.pk)
                    pid, worker = submit(pool, lambda: reverse_schema(errors))
                    assert wait_until_finished_or_blocked(pid, worker) == "blocked"
                    Capa.objects.filter(pk=ctx.capa.pk).update(status="investigating")
            except DatabaseError as exc:
                errors["status"] = exc.__cause__.sqlstate
            worker.result(timeout=20)
        assert not errors, errors
        assert fresh(ctx.capa).status == "investigating"
    finally:
        MigrationExecutor(connection).migrate(leaves)


# ------------------------------------------------------------------------------ C. the zone

NEW_YORK = ZoneInfo("America/New_York")


def closed_late(ctx):
    """Closed at 23:30 in the laboratory's zone yesterday: another day in Auckland."""
    return watched(ctx, days=3, when=local(timezone.localdate() - timedelta(days=1), 23, 30))


def tags_stripped(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html))


def closed_on(html):
    return re.search(r"closed on (\d{4}-\d\d-\d\d)", tags_stripped(html)).group(1)


def watch_text(client, user, ctx):
    client.force_login(user)
    text = plain(client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])))
    return re.search(r"from closing.*?for new nonconformances in", text).group(0)


def test_the_watch_keeps_the_zone_it_was_closed_in(ctx):
    closed_late(ctx)
    assert ctx.watch.zone == settings.TIME_ZONE == "America/New_York"
    with override_settings(TIME_ZONE="Pacific/Auckland"):
        watch = fresh(ctx.watch)
        assert watch.zone == "America/New_York"
        assert watch.started_on == timezone.localdate(watch.started_at, NEW_YORK)
        assert watch.ended_on() == watch.ends_on
        assert watch.started_on != timezone.localdate(
            watch.started_at, ZoneInfo("Pacific/Auckland")
        )


def test_an_early_end_keeps_its_day_in_the_closing_zone_after_a_zone_change(ctx):
    closed_late(ctx)
    reopen(ctx)
    before = fresh(ctx.watch).ended_on()
    assert before == timezone.localdate(fresh(ctx.watch).ended_at, NEW_YORK)
    with override_settings(TIME_ZONE="Pacific/Kiritimati"):
        assert fresh(ctx.watch).ended_on() == before


def test_the_pages_show_the_same_dates_before_and_after_a_zone_change(client, ctx):
    closed_late(ctx)
    [mark] = marks_of(raise_nc(ctx.tech))
    capa_before = watch_text(client, ctx.lead, ctx)
    started = ctx.watch.started_on.isoformat()
    form_before = closed_on(decision_page(client, ctx.lead, mark))
    assert form_before == started
    assert started in capa_before
    with override_settings(TIME_ZONE="Pacific/Auckland"):
        assert watch_text(client, ctx.lead, ctx) == capa_before
        # (the record's own raised and marked dates are instants shown in the active zone)
        assert closed_on(decision_page(client, ctx.lead, mark)) == form_before


def test_the_zone_cannot_be_changed_in_sql(ctx):
    closed_late(ctx)
    base = RecurrenceWatch.objects.filter(pk=ctx.watch.pk)
    refused(lambda: base.update(zone="UTC"), "cannot be changed")
    refused(lambda: base.update(zone=""), "cannot be changed")
    assert fresh(ctx.watch).zone == "America/New_York"


# ------------------------------------------------------------------------------ D. early end


def test_an_end_is_within_the_watch_in_the_database(ctx):
    watched(ctx)
    watch = ctx.watch
    base = RecurrenceWatch.objects.filter(pk=watch.pk)
    for when in (
        watch.started_at - timedelta(microseconds=1),
        watch.ends_at,
        watch.ends_at + timedelta(days=1),
    ):
        with pytest.raises(IntegrityError, match="recurrence_watch_ended_while_running"):
            with transaction.atomic():
                base.update(ended_at=when, ended_by=ctx.lead)
    assert fresh(watch).ended_at is None
    base.update(ended_at=watch.started_at, ended_by=ctx.lead)  # the start itself is allowed
    assert fresh(watch).ended_at == watch.started_at
    ctx_end = watch.ends_at - timedelta(microseconds=1)
    other = RecurrenceWatch.objects.filter(pk=watch.pk)
    refused(lambda: other.update(ended_at=ctx_end), "recorded once")


def test_an_end_just_before_the_natural_end_is_allowed(ctx):
    watched(ctx)
    RecurrenceWatch.objects.filter(pk=ctx.watch.pk).update(
        ended_at=ctx.watch.ends_at - timedelta(microseconds=1), ended_by=ctx.lead
    )
    assert fresh(ctx.watch).ended_at is not None


def test_the_trigger_clamps_a_database_clock_behind_the_start(ctx):
    watched(ctx, when=timezone.now() + timedelta(minutes=10))
    assert ctx.watch.started_at > timezone.now()
    raw_reopen(ctx.capa)
    ended = fresh(ctx.watch)
    assert ended.ended_at == ended.started_at and ended.ended_by is None


# ------------------------------------------------------------------------------ E. wording


def test_the_nonconformance_panel_says_when_the_area_and_source_were_matched(client, ctx):
    watched(ctx)
    nc = raise_nc(ctx.tech, area="Elsewhere")
    correct(ctx, nc, area=AREA)
    client.force_login(ctx.lead)
    text = plain(client.get(reverse("nonconformance:detail", args=[nc.pk])))
    assert "marked when its area and source were" in text
    assert "with the same area" not in text


def next_steps(client, ctx, mark):
    return tags_stripped(decision_page(client, ctx.lead, mark))


def test_next_steps_by_the_capas_state(client, ctx):
    watched(ctx)
    [mark] = marks_of(raise_nc(ctx.tech))
    text = next_steps(client, ctx, mark)
    assert f"a supervisor can reopen {ctx.capa.number} to change its plan" in text
    reopen(ctx)
    assert cur(ctx).status == "implementing"
    text = next_steps(client, ctx, mark)
    assert f"{ctx.capa.number} is open again: its owner or a supervisor can change its plan" in text
    capa.status(ctx, "effectiveness_check")
    text = next_steps(client, ctx, mark)
    assert "its plan changes once it is back in Implementing" in text
    assert "Effectiveness check" in text and "can change its plan" not in text
    Capa.objects.filter(pk=ctx.capa.pk).update(status="plan_approval")
    text = next_steps(client, ctx, mark)
    # Adopted in round 3: a plan waiting for approval changes once returned, whatever status the
    # return leads to (Investigating for a first plan, Implementing otherwise).
    assert "its plan waiting for approval: returned for changes, its plan can change" in text
    assert "back in Implementing" not in text and "reopen" not in text


def test_next_steps_by_the_nonconformances_state(client, ctx):
    watched(ctx)
    open_nc = raise_nc(ctx.tech)
    [open_mark] = marks_of(open_nc)
    assert f"a CAPA can be started from {open_nc.number}" in next_steps(client, ctx, open_mark)
    done = capa.ready_nc(ctx)
    correct(ctx, done, area=AREA)
    [done_mark] = marks_of(done)
    capa.no_capa(ctx, done)
    assert capa.close_nc(ctx, done).is_closed
    text = next_steps(client, ctx, done_mark)
    assert "started from" not in text and "can reopen" in text
