"""Mixed releases, simultaneous CAPA work, and PostgreSQL migration 0010 on synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from time import monotonic, sleep
from unittest.mock import patch

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import AuditEvent
from nonconformance import recurrence
from nonconformance.models import Capa, RecurrenceWatch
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
from nonconformance.tests.test_review_recurrence_round1_concurrency import complaint_nc, submit
from nonconformance.tests.test_review_recurrence_round1_upgrade import PREVIOUS

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db(transaction=True)


def wait_until_finished_or_blocked(pid, future):
    """Advance only after the operation finishes or PostgreSQL sees our transaction holding it."""
    deadline = monotonic() + 15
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


# Adopted in round 2. Documented limit (docs/architecture.md, recurrence watch): the release before
# 0010, still serving during an upgrade, takes no watches' lock, so a reopening or an owner change
# it makes at the same moment as a raise or correction on this release is not ordered against it.
UPGRADE_WINDOW = (
    "Documented limit: a change made at the same moment by the release before 0010, serving during "
    "an upgrade, takes no watches' lock"
)

# Adopted in round 2. Documented (docs/architecture.md, recurrence watch): an end the database
# records for a reopening by the release before 0010 names nobody and writes no event; the
# reopening's own capa.reopened event is its record.
DATABASE_END = "Documented: an end recorded by the database writes no capa.recurrence_watch_ended"


@pytest.mark.parametrize("writer", ["previous-release", "sql"])
@pytest.mark.parametrize("source", ["internal", "complaint"])
@pytest.mark.parametrize(
    "commit",
    [
        pytest.param(
            True, id="commit", marks=pytest.mark.xfail(strict=True, reason=UPGRADE_WINDOW)
        ),
        pytest.param(False, id="rollback"),
    ],
)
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
            pid, worker = submit(pool, raise_record)
            wait_until_finished_or_blocked(pid, worker)
            transaction.set_rollback(not commit)
        record = worker.result(timeout=15)
    watch = fresh(ctx.watch)
    assert record.raised_at >= end
    assert watch.ended_at == (end if commit else None)
    assert [m.watch_id for m in marks_of(record)] == ([] if commit else [watch.pk])


def without_later_apps():
    """Unapply the internal audits app, whose migrations depend on nonconformance's, before a race:
    reversing to 0009 would otherwise also reverse its migrations (and their trigger on external
    record links) inside the race, which these tests are not about."""
    MigrationExecutor(connection).migrate([("internal_audits", None)])


def test_reversal_with_an_in_flight_previous_release_reopening(ctx):
    prepare(ctx, (AREA, "internal"), legacy=True)
    close(ctx)
    assert not RecurrenceWatch.objects.exists()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    errors = {}

    def reverse_schema():
        try:
            MigrationExecutor(connection).migrate(PREVIOUS)
        except DatabaseError as exc:
            errors["migration"] = exc.__cause__.sqlstate

    try:
        without_later_apps()
        with ThreadPoolExecutor(1) as pool:
            try:
                with transaction.atomic():
                    Capa.objects.select_for_update().get(pk=ctx.capa.pk)
                    pid, worker = submit(pool, reverse_schema)
                    assert wait_until_finished_or_blocked(pid, worker) == "blocked"
                    raw_reopen(ctx.capa)
            except DatabaseError as exc:
                errors["reopening"] = exc.__cause__.sqlstate
            worker.result(timeout=15)
        assert not errors, f"PostgreSQL aborted an operation: {errors}"
        assert RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
        assert not fresh(ctx.capa).is_closed
    finally:
        MigrationExecutor(connection).migrate(leaves)


def test_a_closing_with_no_period_and_its_eligible_schema_reversal_can_both_commit(
    ctx, monkeypatch
):
    from nonconformance import capa_services

    prepare(ctx, (AREA, "internal"), legacy=True)
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    errors = {}
    jobs = []
    lock = capa_services._lock

    def reverse_schema():
        try:
            MigrationExecutor(connection).migrate(PREVIOUS)
        except DatabaseError as exc:
            errors["migration"] = exc.__cause__.sqlstate

    try:
        without_later_apps()
        with ThreadPoolExecutor(1) as pool:

            def reverse_after_capa_lock(*args, **kwargs):
                result = lock(*args, **kwargs)
                pid, future = submit(pool, reverse_schema)
                jobs.append(future)
                assert wait_until_finished_or_blocked(pid, future) == "blocked"
                return result

            monkeypatch.setattr(capa_services, "_lock", reverse_after_capa_lock)
            try:
                close(ctx)
            except DatabaseError as exc:
                errors["closing"] = exc.__cause__.sqlstate
            assert len(jobs) == 1
            jobs[0].result(timeout=15)
        assert not errors, f"PostgreSQL aborted an operation: {errors}"
        assert fresh(ctx.capa).is_closed
        assert RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(leaves)


def test_forward_migration_waits_for_a_reopening_on_the_0009_schema(ctx):
    prepare(ctx, (AREA, "internal"), legacy=True)
    close(ctx)  # no period, so a downgrade is eligible
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(PREVIOUS)
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                previous_release_reopen(ctx)
                pid, migrating = submit(pool, lambda: MigrationExecutor(connection).migrate(leaves))
                assert wait_until_finished_or_blocked(pid, migrating) == "blocked"
            migrating.result(timeout=15)
        assert not fresh(ctx.capa).is_closed and not RecurrenceWatch.objects.exists()
        set_days(ctx, 7)
        capa.status(ctx, "effectiveness_check")
        capa.check(ctx)
        close(ctx)
        watch = RecurrenceWatch.objects.get(capa=ctx.capa)
        assert watch.period_days == 7 and watch.ended_at is None
        raw_reopen(ctx.capa)
        assert fresh(watch).ended_at is not None
    finally:
        MigrationExecutor(connection).migrate(leaves)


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
