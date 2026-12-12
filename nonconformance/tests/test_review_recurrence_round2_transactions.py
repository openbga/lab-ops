"""Mixed releases, simultaneous CAPA work, and PostgreSQL migration 0010 on synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from time import monotonic, sleep
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import AuditEvent
from nonconformance import recurrence
from nonconformance.models import Capa, Nonconformance, RecurrenceWatch
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import (
    AREA,
    close,
    fresh,
    marks_of,
    prepare,
    raise_nc,
    reopen,
    set_days,
    watched,
)
from nonconformance.tests.test_recurrence_round1_fixes import raw_reopen
from nonconformance.tests.test_review_recurrence_round1_concurrency import (
    complaint_nc,
    submit,
    wait_for_watch_lock,
)
from nonconformance.tests.test_review_recurrence_round1_upgrade import PREVIOUS, at_0010

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db(transaction=True)


def wait_until_finished_or_blocked(pid, future, *, timeout=15):
    """Advance only after the operation finishes or PostgreSQL sees our transaction holding it."""
    deadline = monotonic() + timeout
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
            if cursor.fetchone()[0]:
                return "blocked"
            if future.done():
                future.result()
                return "finished"
            sleep(0.02)
    pytest.fail("Second connection neither finished nor waited for the first")


def previous_release_reopen(world):
    # The 4225238 service made the same CAPA change and audit entry, without the watch calls.
    with patch.object(recurrence, "hold_watches"), patch.object(recurrence, "end_watch"):
        return reopen(world)


# Adopted in round 2. Documented (docs/architecture.md, recurrence watch): an end the database
# records for a reopening by the release before 0010 names nobody and writes no event; the
# reopening's own capa.reopened event is its record.
DATABASE_END = "Documented: an end recorded by the database writes no capa.recurrence_watch_ended"


@pytest.mark.parametrize("writer", ["previous-release", "sql"])
@pytest.mark.parametrize("source", ["internal", "complaint"])
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_raise_during_a_previous_release_reopening(ctx, complaint, source, commit, writer):
    watched(ctx, specs=((AREA, source),))
    raise_record = (
        partial(raise_nc, ctx.tech)
        if source == "internal"
        else partial(complaint_nc, ctx, complaint)
    )
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            if writer == "previous-release":
                previous_release_reopen(ctx)
            else:
                raw_reopen(ctx.capa)
            end = fresh(ctx.watch).ended_at
            # Neither writer holds the watches' lock. Marking must refuse the busy CAPA
            # without waiting, and roll back the entire raise before the caller retries.
            records = Nonconformance.objects.count()
            events = AuditEvent.objects.filter(action="nonconformance.raised")
            raised = events.count()
            _, worker = submit(pool, raise_record)
            with pytest.raises(ValidationError, match="A watched CAPA is changing"):
                worker.result(timeout=15)
            assert Nonconformance.objects.count() == records
            assert events.count() == raised
            transaction.set_rollback(not commit)
    record = raise_record()
    watch = fresh(ctx.watch)
    assert record.raised_at >= end
    assert watch.ended_at == (end if commit else None)
    assert [m.watch_id for m in marks_of(record)] == ([] if commit else [watch.pk])


def test_reversal_with_an_in_flight_previous_release_reopening(ctx):
    prepare(ctx, (AREA, "internal"), legacy=True)
    close(ctx)
    assert not RecurrenceWatch.objects.exists()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        at_0010()
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                # Later CAPA columns do not exist on 0010.
                Capa.objects.select_for_update().only("pk").get(pk=ctx.capa.pk)
                pid, worker = submit(pool, lambda: MigrationExecutor(connection).migrate(PREVIOUS))
                assert wait_until_finished_or_blocked(pid, worker) == "blocked"
                raw_reopen(ctx.capa)
            worker.result(timeout=15)
        assert RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
        assert Capa.objects.filter(pk=ctx.capa.pk, status="implementing").exists()
    finally:
        MigrationExecutor(connection).migrate(leaves)


def test_a_closing_with_no_period_and_its_eligible_schema_reversal_can_both_commit(
    ctx, monkeypatch
):
    from nonconformance import capa_services

    prepare(ctx, (AREA, "internal"), legacy=True)
    # Exercise 0010's actual reversal in isolation. The closing service needs later
    # fields (including laboratory_id), and reversing those first would block on a
    # different table lock before 0010 even tries to take the watches' lock.
    loader = MigrationExecutor(connection).loader
    migration = loader.get_migration("nonconformance", "0010_recurrence_watch")
    state = loader.project_state(PREVIOUS)
    jobs = []
    lock = capa_services._lock

    def reverse_schema():
        with connection.schema_editor() as editor:
            migration.unapply(state, editor)

    try:
        with ThreadPoolExecutor(1) as pool:

            def reverse_after_capa_lock(*args, **kwargs):
                result = lock(*args, **kwargs)
                pid, future = submit(pool, reverse_schema)
                jobs.append(future)
                wait_for_watch_lock(pid, future, "ExclusiveLock")
                return result

            monkeypatch.setattr(capa_services, "_lock", reverse_after_capa_lock)
            close(ctx)
            assert len(jobs) == 1
            jobs[0].result(timeout=15)
        assert fresh(ctx.capa).is_closed
        assert RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
    finally:
        if RecurrenceWatch._meta.db_table not in connection.introspection.table_names():
            with connection.schema_editor() as editor:
                migration.apply(state, editor)


def test_forward_migration_waits_for_a_reopening_on_the_0009_schema(ctx):
    prepare(ctx, (AREA, "internal"), legacy=True)
    close(ctx)  # no period, so a downgrade is eligible
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(PREVIOUS)
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                # Write only columns available to the release before recurrence watches.
                raw_reopen(ctx.capa)
                Capa.objects.filter(pk=ctx.capa.pk).update(
                    effectiveness="",
                    effectiveness_note="",
                    effectiveness_checked_by=None,
                    effectiveness_checked_at=None,
                )
                pid, migrating = submit(pool, at_0010)
                assert wait_until_finished_or_blocked(pid, migrating) == "blocked"
            migrating.result(timeout=15)
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert not fresh(ctx.capa).is_closed and not RecurrenceWatch.objects.exists()
    set_days(ctx, 7)
    capa.status(ctx, "effectiveness_check")
    capa.check(ctx)
    close(ctx)
    watch = RecurrenceWatch.objects.get(capa=ctx.capa)
    assert watch.period_days == 7 and watch.ended_at is None
    raw_reopen(ctx.capa)
    assert fresh(watch).ended_at is not None


@pytest.mark.xfail(strict=True, reason=DATABASE_END)
def test_a_watch_end_can_be_located_by_its_documented_history_event(ctx):
    watched(ctx)
    previous_release_reopen(ctx)
    assert fresh(ctx.watch).ended_at is not None
    assert AuditEvent.objects.filter(action="capa.reopened").exists()
    ends = AuditEvent.objects.filter(
        action="capa.recurrence_watch_ended", after__watch_id=ctx.watch.pk
    )
    assert ends.exists(), "The CAPA reopening is audited, but its watch has no watch-ended event"
