"""Interleaved service transactions for synthetic CAPA recurrence watches."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Empty, Queue
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction

from nonconformance import capa_services, recurrence, services, signing
from nonconformance.models import RecurrenceWatch
from nonconformance.tests import test_capa_services as capa_cases
from nonconformance.tests.test_recurrence import (
    AREA,
    capa_closings,
    close,
    correct,
    fresh,
    marks_of,
    prepare,
    raise_nc,
    reopen,
    set_days,
    watched,
)

ctx = capa_cases.ctx
helper = capa_cases.helper
pytestmark = pytest.mark.django_db(transaction=True)


def submit(pool, operation):
    """Launch a service in its own database session and publish its backend pid."""
    started = Queue()

    def run():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                started.put(cursor.fetchone()[0])
            return operation()
        finally:
            connection.close()

    future = pool.submit(run)
    return started.get(timeout=15), future


def wait_for_watch_lock(pid, future, mode):
    """Wait for PostgreSQL to confirm the worker is waiting on THIS transaction's watch lock."""
    deadline = monotonic() + 15
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute(
                """
                SELECT EXISTS (
                    SELECT FROM pg_locks
                    WHERE pid = %s AND locktype = 'advisory' AND NOT granted
                      AND classid = %s AND objid = %s AND mode = %s
                ) AND pg_backend_pid() = ANY(pg_blocking_pids(%s))
                """,
                [pid, recurrence.WATCH_LOCK >> 32, recurrence.WATCH_LOCK & 0xFFFFFFFF, mode, pid],
            )
            if cursor.fetchone()[0]:
                return
            if future.done():
                future.result()
                pytest.fail("The other service committed before the watch lock was released.")
            sleep(0.02)
    pytest.fail(f"The other session never waited for the watch lock in {mode}.")


def committed_in_order(first, second, mode, *, rollback=False):
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            first_result = first()
            pid, later = submit(pool, second)
            wait_for_watch_lock(pid, later, mode)
            if rollback:
                transaction.set_rollback(True)
        return first_result, later.result(timeout=20)


def complaint_nc(world, ticket):
    return services.open_from_complaint(
        actor=world.agent,
        request=ticket,
        expected_revision=ticket.revision,
        title="Synthetic follow-up",
        description="A recurring synthetic complaint",
        severity="minor",
        area=AREA,
    )


@pytest.mark.parametrize("transition", ["close", "reopen", "settings"])
@pytest.mark.parametrize("source", ["internal", "complaint"])
def test_new_record_waits_for_watch_writer_and_matches_committed_state(
    ctx, complaint, transition, source
):
    set_days(ctx, 30)
    prepare(ctx, (AREA, source))
    if transition == "close":
        change = partial(close, ctx)
    else:
        close(ctx)
        change = partial(reopen, ctx) if transition == "reopen" else partial(set_days, ctx, None)
    new_record = (
        partial(raise_nc, ctx.tech)
        if source == "internal"
        else partial(complaint_nc, ctx, complaint)
    )
    _, nc = committed_in_order(change, new_record, "ShareLock")

    watch = RecurrenceWatch.objects.get(capa=ctx.capa)
    if transition == "reopen":
        assert watch.ended_at <= nc.raised_at
        assert marks_of(nc) == []
    else:
        assert watch.started_at <= nc.raised_at
        assert [row.watch_id for row in marks_of(nc)] == [watch.pk]
        if transition == "settings":
            assert recurrence.watch_days() == 0 and watch.period_days == 30


@pytest.mark.parametrize("transition", ["close", "reopen"])
def test_watch_writer_waits_for_record_raised_first(ctx, transition):
    set_days(ctx, 30)
    prepare(ctx, (AREA, "internal"))
    if transition == "reopen":
        close(ctx)
    change = partial(close if transition == "close" else reopen, ctx)
    nc, _ = committed_in_order(partial(raise_nc, ctx.tech), change, "ExclusiveLock")

    watch = RecurrenceWatch.objects.get(capa=ctx.capa)
    if transition == "close":
        assert nc.raised_at < watch.started_at and marks_of(nc) == []
    else:
        assert nc.raised_at < watch.ended_at
        assert [row.watch_id for row in marks_of(nc)] == [watch.pk]


@pytest.mark.parametrize("period_first", [True, False])
def test_closing_signs_period_in_commit_order(ctx, period_first):
    set_days(ctx, 7)
    prepare(ctx, (AREA, "internal"))
    sign = partial(close, ctx)
    change_period = partial(set_days, ctx, 41)
    first, second = (change_period, sign) if period_first else (sign, change_period)
    committed_in_order(first, second, "ExclusiveLock")

    watch = RecurrenceWatch.objects.get(capa=ctx.capa)
    [closing] = capa_closings(ctx)
    assert closing.intact and closing.pk == watch.closing_id
    signed_days = closing.signed["recurrence_watch"]["days"]
    assert signed_days == watch.period_days == (41 if period_first else 7)
    assert recurrence.watch_days() == 41


def test_correction_while_watch_reopening_uses_original_time(ctx):
    watched(ctx)
    nc = raise_nc(ctx.tech, area="Shipping")
    assert marks_of(nc) == []
    # Let the correction finish its reads and writes with the end still uncommitted.
    # The deferred foreign key for the new mark may wait for the watch at commit.
    corrected = Queue()

    def update():
        with transaction.atomic():
            result = correct(ctx, nc, actor=ctx.lead2, area=AREA)
            corrected.put(result.pk)

    # Adopted in round 1: a correction now holds the watches' lock shared (round 1 finding 4), so
    # it waits for the reopening, which holds it exclusively, and runs once that commits.
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            reopen(ctx)
            _, future = submit(pool, update)
            with pytest.raises(Empty):
                corrected.get(timeout=2)
        assert corrected.get(timeout=15) == nc.pk
        future.result(timeout=20)
    watch = fresh(ctx.watch)
    assert watch.started_at <= nc.raised_at < watch.ended_at
    assert [row.watch_id for row in marks_of(nc)] == [watch.pk]


@pytest.mark.parametrize("transition", ["close", "reopen"])
def test_rolled_back_watch_transition_leaves_waiting_raise_in_original_state(ctx, transition):
    set_days(ctx, 30)
    prepare(ctx, (AREA, "internal"))
    if transition == "reopen":
        close(ctx)
    transition_service = close if transition == "close" else reopen
    _, nc = committed_in_order(
        partial(transition_service, ctx), partial(raise_nc, ctx.tech), "ShareLock", rollback=True
    )
    watches = RecurrenceWatch.objects.filter(capa=ctx.capa)
    if transition == "close":
        assert not watches.exists() and marks_of(nc) == []
    else:
        watch = watches.get()
        assert watch.ended_at is None
        assert [row.watch_id for row in marks_of(nc)] == [watch.pk]


@pytest.mark.parametrize(
    "change", [{"area": "Dispatch"}, {"source": "audit"}], ids=["area", "source"]
)
def test_close_waits_for_uncommitted_linked_correction_and_refuses_old_signature(ctx, change):
    set_days(ctx, 30)
    prepare(ctx, (AREA, "internal"))
    capa = fresh(ctx.capa)
    shown = signing.facts_digest(capa_services.closing_facts(capa), ctx.lead2)
    sign = partial(
        capa_services.close,
        actor=ctx.lead2,
        capa=capa,
        expected_revision=capa.revision,
        shown_digest=shown,
        note="Synthetic review complete.",
    )
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            correct(ctx, ctx.linked_ncs[0], **change)
            pid, later = submit(pool, sign)
            deadline = monotonic() + 15
            with connection.cursor() as cursor:
                while monotonic() < deadline:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                    if cursor.fetchone()[0]:
                        break
                    if later.done():
                        later.result()
                        pytest.fail("The signature committed before the linked correction.")
                    sleep(0.02)
                else:
                    pytest.fail("The signature never waited for the linked correction.")
        with pytest.raises(ValidationError) as refused:
            later.result(timeout=20)
    assert refused.value.messages == [signing.SIGNED_CHANGED]
    assert not fresh(capa).is_closed and not capa.closings.exists()
    assert not RecurrenceWatch.objects.filter(capa=capa).exists()
