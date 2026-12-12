"""Neighbour checks of the round 1 fixes of the recurrence watch: the settings form of the release
before, the database ending a watch when a CAPA leaves Closed, `ends_at`, the watches' lock on
changing an owner and on a correction, the closing's text, primary keys, the closing's shape, the
decision form's text and `ended_on`. All data is synthetic."""

# ruff: noqa: F811
import re
import threading
from datetime import UTC, date, datetime, time, timedelta
from html import unescape
from queue import Queue
from time import monotonic, sleep

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from jobs.models import Notice
from nonconformance import capa_services, recurrence
from nonconformance.models import (
    Capa,
    CapaClosing,
    PossibleRecurrence,
    RecurrenceWatch,
)
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    AREA,
    ZONE,
    at,
    close,
    correct,
    cur,
    fresh,
    legacy_facts,
    local,
    marks_of,
    prepare,
    raise_nc,
    refused,
    reopen,
    set_days,
    sign_facts,
    watched,
)

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize


def main(response):
    page = response.content.decode()
    return unescape(page[page.index("<main") : page.index("</main>")])


def plain(response):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", main(response)))


@pytest.fixture
def w(ctx):
    return watched(ctx)


def raw_reopen(capa, status="implementing"):
    """What the release before did: the CAPA leaves Closed, written beneath the services."""
    Capa.objects.filter(pk=capa.pk).update(
        status=status,
        closed_at=None,
        closed_by=None,
        closure_note="",
        revision=F("revision") + 1,
    )


# ------------------------------------------------------------------------------ 1. settings form

SETTINGS = "nonconformance:capa-settings"


def post_settings(client, **over):
    data = {
        "reason": "Use the revised risk procedure.",
        "expected_revision": capa_services.current_settings().revision,
        "risk_levels": "",
        "root_cause_methods": "",
        **over,
    }
    return client.post(reverse(SETTINGS), data)


def test_a_form_without_the_period_keeps_it(client, ctx):
    set_days(ctx, 30)
    client.force_login(ctx.lead)
    response = post_settings(client, risk_levels="Low\nHigh")
    assert response.status_code == 302
    saved = capa_services.current_settings()
    assert saved.recurrence_watch_days == 30 and saved.risk_levels == ["Low", "High"]


def test_a_form_with_the_period_empty_clears_it_and_with_a_value_sets_it(client, ctx):
    set_days(ctx, 30)
    client.force_login(ctx.lead)
    assert post_settings(client, recurrence_watch_days="").status_code == 302
    assert capa_services.current_settings().recurrence_watch_days is None
    assert post_settings(client, recurrence_watch_days="12").status_code == 302
    assert capa_services.current_settings().recurrence_watch_days == 12


def test_a_form_without_the_period_at_a_stale_revision_is_refused_as_stale(client, ctx):
    set_days(ctx, 30)
    client.force_login(ctx.lead)
    response = post_settings(client, expected_revision=1, risk_levels="Typed")
    assert response.status_code == 200
    assert "changed after you opened" in response.content.decode()
    saved = capa_services.current_settings()
    assert saved.recurrence_watch_days == 30 and saved.risk_levels == []


def test_a_form_without_the_period_and_nothing_else_changed_is_refused(client, ctx):
    set_days(ctx, 30)
    client.force_login(ctx.lead)
    response = post_settings(client)
    assert response.status_code == 200
    assert "Change at least one entry" in response.content.decode()
    assert capa_services.current_settings().recurrence_watch_days == 30


# ------------------------------------------------------------------------------ 2. the trigger


def test_a_raw_reopening_ends_the_running_watch_with_nobody_named(w):
    before = timezone.now()
    raw_reopen(w.capa)
    ended = fresh(w.watch)
    assert ended.ended_by is None and ended.ended_at is not None
    assert before - timedelta(seconds=1) <= ended.ended_at <= timezone.now() + timedelta(seconds=1)


def test_after_a_raw_reopening_a_new_record_is_not_marked_but_an_earlier_one_is(w):
    early = raise_nc(w.tech, area="")  # raised while the watch runs
    raw_reopen(w.capa)
    assert not marks_of(raise_nc(w.tech))
    correct(w, early, area=AREA)
    [mark] = marks_of(early)
    assert mark.watch_id == w.watch.pk


def test_a_watch_that_ran_its_course_is_not_touched(ctx):
    watched(ctx, days=2, when=local(timezone.localdate() - timedelta(days=10), 10))
    assert ctx.watch.ends_at < timezone.now()
    raw_reopen(ctx.capa)
    assert fresh(ctx.watch).ended_at is None


def test_the_service_names_who_ended_it_and_the_trigger_leaves_it(w):
    reopen(w)
    ended = fresh(w.watch)
    assert ended.ended_by == w.lead and ended.ended_at is not None
    again = ended.ended_at
    raw_reopen(w.capa, "investigating")  # open to open: nothing more to end
    assert fresh(w.watch).ended_at == again and fresh(w.watch).ended_by == w.lead


def test_a_change_between_open_statuses_leaves_watches_alone(ctx):
    watched(ctx)
    other = watched.__globals__["other_world"](ctx)
    prepare(other, (AREA, "internal"))
    close(other)
    running = RecurrenceWatch.objects.get(capa=other.capa)
    raw_reopen(ctx.capa)  # another CAPA leaves Closed: only its own watch ends
    assert fresh(ctx.watch).ended_at is not None and fresh(running).ended_at is None
    Capa.objects.filter(pk=ctx.capa.pk).update(status="investigating")  # open to open
    Capa.objects.filter(pk=other.capa.pk).update(revision=F("revision") + 1)  # no status change
    assert fresh(running).ended_at is None


ENDED = re.compile(r"ended \d{4}-\d\d-\d\d \d\d:\d\d by ")


def test_the_page_shows_an_unnamed_end_without_by_and_a_named_one_with_it(client, ctx):
    watched(ctx)
    raw_reopen(ctx.capa)
    client.force_login(ctx.lead)
    path = reverse("nonconformance:capa-detail", args=[ctx.capa.pk])
    text = plain(client.get(path))
    assert "Ended when it was reopened" in text and "ended 20" in text
    assert not ENDED.search(text)


def test_the_page_names_who_ended_it_when_the_service_did(client, w):
    reopen(w)
    client.force_login(w.lead)
    text = plain(client.get(reverse("nonconformance:capa-detail", args=[w.capa.pk])))
    assert "Ended when it was reopened" in text and ENDED.search(text)


# ------------------------------------------------------------------------------ 3. ends_at


def test_ends_at_is_the_start_of_the_day_after_the_last_day_in_the_laboratory_zone(w):
    from datetime import time

    expected = timezone.make_aware(
        datetime.combine(w.watch.ends_on + timedelta(days=1), time.min), ZONE
    )
    assert w.watch.ends_at == expected and w.watch.started_at < w.watch.ends_at


@names("zone", ["UTC", "America/Los_Angeles", "Pacific/Auckland"])
def test_a_later_change_of_zone_changes_nothing_of_the_watch(ctx, zone):
    watched(ctx, days=1, when=local(timezone.localdate() - timedelta(days=1), 10))
    end = ctx.watch.ends_at
    with override_settings(TIME_ZONE=zone):
        with at(end - timedelta(microseconds=1)):
            inside = raise_nc(ctx.tech)
        with at(end):
            outside = raise_nc(ctx.tech)
        with at(ctx.watch.started_at - timedelta(microseconds=1)):
            before = raise_nc(ctx.tech)
    assert [m.watch_id for m in marks_of(inside)] == [ctx.watch.pk]
    assert not marks_of(outside) and not marks_of(before)
    assert fresh(ctx.watch).ends_at == end


def test_ends_at_cannot_be_changed_in_sql(w):
    base = RecurrenceWatch.objects.filter(pk=w.watch.pk)
    refused(lambda: base.update(ends_at=w.watch.ends_at + timedelta(hours=1)), "cannot be changed")
    refused(lambda: base.update(ends_at=w.watch.ends_at - timedelta(hours=1)), "cannot be changed")
    assert fresh(w.watch).ends_at == w.watch.ends_at


def test_the_check_constraint_wants_ends_at_after_the_start(ctx):
    prepare(ctx, (AREA, "internal"))
    close(ctx)  # no period: a closing without a watch
    closing = CapaClosing.objects.get()
    started = timezone.now()
    values = {
        "capa": ctx.capa,
        "closing": closing,
        "period_days": 5,
        "started_at": started,
        "ends_on": timezone.localdate(),
        "pairs": [{"area": AREA, "key": "receiving", "source": "internal"}],
    }
    for ends_at in (started, started - timedelta(seconds=1)):
        with pytest.raises(IntegrityError, match="recurrence_watch_ends_after"):
            with transaction.atomic():
                RecurrenceWatch.objects.create(ends_at=ends_at, **values)
    with transaction.atomic():
        RecurrenceWatch.objects.create(ends_at=started + timedelta(microseconds=1), **values)


# ------------------------------------------------------------------------------ 4. the lock


def blocked_by(holder, action, *, wait=1.0):
    """Hold the watches' lock in a transaction (`holder`, run in a thread that waits for the
    release), run `action` in another thread, and report: it did not finish within `wait`
    seconds, was blocked in the database, and finished once the lock was released."""
    holding, release = threading.Event(), threading.Event()
    pids, results = Queue(), Queue()

    def hold():
        try:
            with transaction.atomic():
                holder()
                holding.set()
                release.wait(30)
        finally:
            holding.set()
            connection.close()

    def act():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pids.put(cursor.fetchone()[0])
            action()
            results.put("done")
        except BaseException as error:  # reported below
            results.put(repr(error))
        finally:
            connection.close()

    first, second = threading.Thread(target=hold), threading.Thread(target=act)
    first.start()
    try:
        assert holding.wait(15)
        second.start()
        pid = pids.get(timeout=15)
        deadline = monotonic() + 15
        blocked = False
        with connection.cursor() as cursor:
            while monotonic() < deadline and not blocked:
                cursor.execute("SELECT cardinality(pg_blocking_pids(%s)) > 0", [pid])
                blocked = cursor.fetchone()[0]
                sleep(0.025)
        sleep(wait)
        waited = results.empty()
    finally:
        release.set()
        first.join(30)
        if second.ident is not None:
            second.join(30)
    return blocked and waited, results.get(timeout=5)


@pytest.mark.django_db(transaction=True)
def test_changing_the_owner_waits_for_a_holder_of_the_watches_lock(ctx):
    outcome = blocked_by(
        lambda: recurrence.hold_watches(exclusive=False),
        lambda: capa_services.set_owner(
            reason="Assign someone to investigate.",
            actor=ctx.lead,
            capa=cur(ctx),
            expected_revision=cur(ctx).revision,
            owner=ctx.tech,
        ),
    )
    assert outcome == (True, "done")
    assert cur(ctx).owner_id == ctx.tech.pk


@pytest.mark.django_db(transaction=True)
def test_a_correction_waits_while_the_lock_is_held_exclusively_and_then_marks(ctx):
    watched(ctx)
    nc = raise_nc(ctx.lead, area="Elsewhere")
    outcome = blocked_by(
        lambda: recurrence.hold_watches(exclusive=True),
        lambda: correct(ctx, nc, area=AREA),
    )
    assert outcome == (True, "done")
    assert len(marks_of(nc)) == 1


@pytest.mark.django_db(transaction=True)
def test_a_correction_does_not_wait_for_a_shared_holder(ctx):
    watched(ctx)
    nc = raise_nc(ctx.lead, area="Elsewhere")
    waited, outcome = blocked_by(
        lambda: recurrence.hold_watches(exclusive=False),
        lambda: correct(ctx, nc, area=AREA),
        wait=0,
    )
    assert not waited and outcome == "done"


def test_the_notice_goes_to_the_owner_as_it_stands_not_the_former_one(ctx):
    watched(ctx)
    nc = raise_nc(ctx.lead, area="Elsewhere")  # raised while the watch runs
    reopen(ctx)
    capa_services.set_owner(
        reason="Assign someone to investigate.",
        actor=ctx.lead,
        capa=cur(ctx),
        expected_revision=cur(ctx).revision,
        owner=ctx.tech,
    )
    Notice.objects.all().delete()
    correct(ctx, nc, area=AREA)
    [mark] = marks_of(nc)
    [notice] = Notice.objects.filter(topic=recurrence.TOPIC)
    assert notice.recipient == ctx.tech and notice.object_id == mark.pk
    assert not Notice.objects.filter(recipient=ctx.agent, topic=recurrence.TOPIC).exists()


# ------------------------------------------------------------------------------ 5. closing text

NONE_SET = "None: the laboratory has set no recurrence watch."


def test_a_period_without_an_area_names_the_period_and_says_no_watch_starts(client, ctx):
    set_days(ctx, 14)
    prepare(ctx, ("", "internal"))
    client.force_login(ctx.lead2)
    page = main(client.get(reverse("nonconformance:capa-close", args=[ctx.capa.pk])))
    assert "the laboratory's period was 14 days" in page
    assert "no linked nonconformance has an area to watch for" in page
    assert NONE_SET not in page and "For 14 days" not in page
    close(ctx)
    page = main(client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])))
    assert "the laboratory's period was 14 days" in page and "What was signed" in page
    set_days(ctx, 1)  # the signed text does not follow the setting
    page = main(client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])))
    assert "the laboratory's period was 14 days" in page


def test_one_day_is_singular(client, ctx):
    set_days(ctx, 1)
    prepare(ctx, ("", "internal"))
    client.force_login(ctx.lead2)
    page = main(client.get(reverse("nonconformance:capa-close", args=[ctx.capa.pk])))
    assert "the laboratory's period was 1 day," in page


def test_no_period_says_none_set_on_the_page_and_in_what_was_signed(client, ctx):
    prepare(ctx, (AREA, "internal"))
    client.force_login(ctx.lead2)
    page = main(client.get(reverse("nonconformance:capa-close", args=[ctx.capa.pk])))
    assert NONE_SET in page
    close(ctx)
    page = main(client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])))
    assert NONE_SET in page


def test_the_signed_records_show_their_area_and_source(client, ctx):
    set_days(ctx, 14)
    prepare(ctx, (AREA, "internal"), ("", "audit"))
    close(ctx)
    client.force_login(ctx.lead)
    page = plain(client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])))
    assert f"{AREA}, Found internally" in page and "no area, Audit finding" in page


# ------------------------------------------------------------------------------ 6. primary keys


def test_a_primary_key_cannot_be_changed_on_either_table(w):
    nc = raise_nc(w.tech)
    [mark] = marks_of(nc)
    recurrence.decide(
        actor=w.agent, mark=mark, expected_revision=1, decision="recurrence", note="Again."
    )
    for table, pk in (
        ("nonconformance_recurrencewatch", w.watch.pk),
        ("nonconformance_possiblerecurrence", mark.pk),  # decided
    ):

        def move(table=table, pk=pk):
            with connection.cursor() as cursor:
                cursor.execute(f"UPDATE {table} SET id = id + 100000 WHERE id = %s", [pk])

        refused(move, "cannot be changed")
    undecided = raise_nc(w.tech)
    [waiting] = marks_of(undecided)

    def move_waiting():
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE nonconformance_possiblerecurrence SET id = id + 100000 WHERE id = %s",
                [waiting.pk],
            )

    refused(move_waiting, "cannot be changed")
    assert PossibleRecurrence.objects.filter(pk__in=[mark.pk, waiting.pk]).count() == 2
    assert RecurrenceWatch.objects.filter(pk=w.watch.pk).exists()


# ------------------------------------------------------------------------------ 7. closing shape


@names("days, intact", [(0, True), (1, True), (730, True), (731, False), (100000, False)])
def test_the_period_in_a_closing_is_within_the_limit(ctx, days, intact):
    prepare(ctx, (AREA, "internal"))
    facts = capa_services.closing_facts(cur(ctx))
    facts["recurrence_watch"] = {"days": days}
    assert sign_facts(ctx, cur(ctx), facts) is intact


@names("source", ["", " ", "\t\n"])
def test_a_linked_record_without_a_source_is_not_intact(ctx, source):
    prepare(ctx, (AREA, "internal"))
    capa = cur(ctx)
    assert sign_facts(ctx, capa, capa_services.closing_facts(capa))
    facts = capa_services.closing_facts(capa)
    facts["nonconformances"][0]["source"] = source
    assert not sign_facts(ctx, capa, facts)


def test_an_older_closing_without_area_source_or_watch_is_intact(ctx):
    prepare(ctx, (AREA, "internal"))
    capa = cur(ctx)
    assert sign_facts(ctx, capa, legacy_facts(capa_services.closing_facts(capa)))


# ------------------------------------------------------------------------------ 8/9. the form

DECISION = "nonconformance:recurrence-decision"


def decision_page(client, user, mark):
    client.force_login(user)
    return main(client.get(reverse(DECISION, args=[mark.pk])))


def evening():
    """01:05 UTC tomorrow: still the laboratory's evening of the day before."""
    tomorrow = timezone.now().astimezone(UTC).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(1, 5), tzinfo=UTC)


def shown_day(page, words):
    """The date of the <time> element right after `words` on the decision form."""
    found = re.findall(rf'{words} <time datetime="[^"]+">(\d{{4}}-\d{{2}}-\d{{2}})</time>', page)
    assert len(found) == 1, (words, found)
    return found[0]


def test_the_form_says_what_the_record_was_when_it_was_marked(client, ctx):
    # Closed, raised and marked in the laboratory's evening, when its day and the UTC day differ:
    # each date is read from its own element, so a date shown on the UTC day cannot pass.
    moment = evening()
    w = watched(ctx, when=moment)
    with at(moment + timedelta(minutes=1)):
        nc = raise_nc(w.tech, area="Receiving")
    [mark] = marks_of(nc)
    with at(moment + timedelta(minutes=5)):
        correct(w, nc, area="Somewhere else entirely")
        correct(w, fresh(nc), source="audit")
    page = decision_page(client, w.agent, mark)
    assert "when its area was" in page and "Receiving" in page and "Found internally" in page
    assert "Somewhere else entirely" not in page and "Audit finding" not in page
    zone = mark.watch.laboratory_zone
    lab_day = mark.marked_at.astimezone(zone).date()
    assert lab_day != mark.marked_at.astimezone(UTC).date()
    assert shown_day(page, "marked") == lab_day.isoformat()
    assert shown_day(page, ", raised") == nc.raised_at.astimezone(zone).date().isoformat()
    assert w.watch.started_on != w.watch.started_at.astimezone(UTC).date()
    assert shown_day(page, "closed on") == w.watch.started_on.isoformat()


def test_the_form_on_a_closed_capa_offers_reopening(client, w):
    nc = raise_nc(w.tech)
    page = decision_page(client, w.lead, marks_of(nc)[0])
    assert f"a supervisor can reopen {w.capa.number} to change its plan" in page
    assert "is open again" not in page


def test_the_form_on_a_reopened_capa_says_it_is_open_again(client, w):
    nc = raise_nc(w.tech)
    mark = marks_of(nc)[0]
    reopen(w)
    page = decision_page(client, w.lead, mark)
    assert f"{w.capa.number} is open again" in page and "can reopen" not in page


# ------------------------------------------------------------------------------ 10. ended_on


def test_ended_on_follows_the_last_moment_covered():
    day = date(2031, 7, 10)
    # Adopted in round 2: ended_on never goes before the watch's start, so the watch has one.
    base = {"ends_on": day + timedelta(days=30), "started_at": local(day - timedelta(days=5), 9)}
    midnight = local(day, 0, 0, 0)
    assert RecurrenceWatch(ended_at=midnight, **base).ended_on(ZONE) == day - timedelta(days=1)
    just_after = midnight + timedelta(microseconds=1)
    assert RecurrenceWatch(ended_at=just_after, **base).ended_on(ZONE) == day
    assert RecurrenceWatch(ended_at=None, **base).ended_on(ZONE) == base["ends_on"]
    late = local(day + timedelta(days=60), 9)
    assert RecurrenceWatch(ended_at=late, **base).ended_on(ZONE) == base["ends_on"]
