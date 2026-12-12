"""PostgreSQL migration and cutoff checks on synthetic CAPA records."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from jobs.models import Notice
from nonconformance import recurrence
from nonconformance.models import RecurrenceWatch
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import (
    AREA,
    close,
    fresh,
    marks_of,
    prepare,
    raise_nc,
    set_days,
    watched,
)
from nonconformance.tests.test_recurrence_round1_fixes import raw_reopen
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round1_upgrade import PREVIOUS, at_0010
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


# Adopted in round 3. Documented limit (docs/architecture.md, recurrence watch): reversing 0010 is
# DDL to run as a maintenance step; against live traffic PostgreSQL can choose it as a deadlock
# victim, and it then rolls back whole, changing nothing.
REVERSAL_LIVE = (
    "Documented limit: a reversal of 0010 run beside live traffic can be a deadlock victim and "
    "rolls back whole"
)


# The migrations that came after 0010 are unapplied before each race below (at_0010), so that the
# race reverses 0010 alone, as when these tests were adopted.


def pending_relations(pid):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT relation::regclass::text FROM pg_locks
            WHERE pid = %s AND NOT granted AND relation IS NOT NULL
        """,
            [pid],
        )
        return [name for (name,) in cursor.fetchall()]


def reverse_or_reason():
    try:
        MigrationExecutor(connection).migrate(PREVIOUS)
    except DatabaseError as exc:
        return exc.__cause__.sqlstate, str(exc).splitlines()[0]
    return None


@pytest.mark.xfail(strict=True, reason=REVERSAL_LIVE)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["decision", "notice"])
def test_ineligible_reversal_leaves_unfinished_recurrence_work_to_commit(ctx, operation):
    watched(ctx, legacy=True)
    [mark] = marks_of(raise_nc(ctx.tech))
    notice = Notice.objects.get(topic=recurrence.TOPIC, object_id=mark.pk)
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    futures = []
    waiting_on = []
    outcome = None
    try:
        at_0010()
        with ThreadPoolExecutor(1) as pool:

            def after_first_mark_read(execute, sql, params, many, context):
                value = execute(sql, params, many, context)
                if not futures and 'FROM "nonconformance_possiblerecurrence"' in sql:
                    pid, future = submit(pool, reverse_or_reason)
                    futures.append(future)
                    if wait_until_finished_or_blocked(pid, future) == "blocked":
                        waiting_on.extend(pending_relations(pid))
                return value

            try:
                with transaction.atomic(), connection.execute_wrapper(after_first_mark_read):
                    if operation == "decision":
                        recurrence.decide(
                            actor=ctx.agent,
                            mark=mark,
                            expected_revision=mark.revision,
                            decision="recurrence",
                            note="The same labelling step failed again.",
                        )
                    else:
                        assert recurrence.prepare_recurrence_notice(notice) is not None
            except DatabaseError as exc:
                outcome = exc.__cause__.sqlstate
            assert len(futures) == 1
            reason = futures[0].result(timeout=20)
        assert (outcome, reason and reason[0]) == (None, "P0001"), (
            f"Expected the retained-history refusal, migration waited on {waiting_on}"
        )
        assert "0010 cannot be reversed" in reason[1]
        assert fresh(mark).is_waiting == (operation == "notice")
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.parametrize("first", ["before", "at", "after"])
def test_clock_crossing_the_cutoff_cannot_abort_a_reopening(ctx, first):
    """Give the installed trigger a transaction-local clock that advances across its cutoff."""
    watched(ctx)
    watch = ctx.watch
    offset = {"before": -1, "at": 0, "after": 1}[first]
    initial = watch.ends_at + timedelta(microseconds=offset)
    following = initial + timedelta(microseconds=1)
    with connection.cursor() as cursor:
        cursor.execute("CREATE SCHEMA round3_test_clock")
        cursor.execute("CREATE SEQUENCE round3_test_clock.reads")
        cursor.execute(
            "SELECT set_config('round3.first', %s, true), set_config('round3.second', %s, true)",
            [initial.isoformat(), following.isoformat()],
        )
        cursor.execute("""
            CREATE FUNCTION round3_test_clock.clock_timestamp() RETURNS timestamptz
            LANGUAGE sql VOLATILE AS $$
                SELECT CASE WHEN nextval('round3_test_clock.reads') = 1
                     THEN current_setting('round3.first')::timestamptz
                     ELSE current_setting('round3.second')::timestamptz END
            $$
        """)
        cursor.execute("SET LOCAL search_path TO round3_test_clock, pg_catalog, public")
        raw_reopen(ctx.capa)
        cursor.execute("SELECT is_called FROM round3_test_clock.reads")
        assert cursor.fetchone()[0]
    ended = fresh(watch)
    assert not fresh(ctx.capa).is_closed
    if ended.ended_at is not None:
        assert ended.started_at <= ended.ended_at < ended.ends_at and ended.ended_by_id is None
    if first != "before":
        assert ended.ended_at is None


@pytest.mark.django_db(transaction=True)
def test_new_zone_and_interval_constraint_return_after_an_eligible_downgrade(ctx):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    tz_name = "Australia/Lord_Howe"
    from django.test import override_settings

    try:
        MigrationExecutor(connection).migrate(PREVIOUS)
        assert RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(leaves)
    with override_settings(TIME_ZONE=tz_name):
        watched(ctx)
    assert fresh(ctx.watch).zone == tz_name
    with (
        pytest.raises(DatabaseError, match="recurrence_watch_ended_while_running"),
        transaction.atomic(),
    ):
        RecurrenceWatch.objects.filter(pk=ctx.watch.pk).update(ended_at=ctx.watch.ends_at)
    raw_reopen(ctx.capa)
    assert fresh(ctx.watch).ended_at and fresh(ctx.watch).ended_by_id is None


@pytest.mark.django_db(transaction=True)
def test_reversal_sees_the_rollback_of_the_only_new_watch_and_period(ctx):
    prepare(ctx, (AREA, "internal"), legacy=True)
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                set_days(ctx, 4)
                close(ctx)
                assert RecurrenceWatch.objects.filter(capa=ctx.capa).exists()
                # The closing service needs the current schema. This reversal must
                # unapply later migrations before it reaches the caller's locks.
                pid, migration = submit(pool, reverse_or_reason)
                assert wait_until_finished_or_blocked(pid, migration, timeout=120) == "blocked"
                transaction.set_rollback(True)
            assert migration.result(timeout=120) is None
        assert RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert not fresh(ctx.capa).is_closed and not RecurrenceWatch.objects.exists()


@pytest.mark.xfail(strict=True, reason=REVERSAL_LIVE)
@pytest.mark.django_db(transaction=True)
def test_eligible_reversal_can_finish_beside_a_capa_edit_that_already_holds_its_actor(ctx):
    from nonconformance import capa_services

    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    futures = []
    waiting_on = []
    editor_error = None

    try:
        at_0010()
        with ThreadPoolExecutor(1) as pool:

            def after_actor(execute, sql, params, many, context):
                result = execute(sql, params, many, context)
                if not futures and 'FROM "accounts_user"' in sql and "FOR KEY SHARE" in sql:
                    pid, pending = submit(pool, reverse_or_reason)
                    futures.append(pending)
                    if wait_until_finished_or_blocked(pid, pending) == "blocked":
                        waiting_on.extend(pending_relations(pid))
                return result

            try:
                with connection.execute_wrapper(after_actor):
                    capa_services.update_details(
                        actor=ctx.agent,
                        capa=ctx.capa,
                        expected_revision=ctx.capa.revision,
                        title="Updated during schema reversal",
                        problem=ctx.capa.problem,
                        origin=ctx.capa.origin,
                        reason="Correct the synthetic title.",
                    )
            except DatabaseError as exc:
                editor_error = exc.__cause__.sqlstate
            assert len(futures) == 1
            reason = futures[0].result(timeout=20)
        assert (editor_error, reason and reason[0]) == (None, None), (
            f"Migration waited on {waiting_on}"
        )
        assert fresh(ctx.capa).title == "Updated during schema reversal"
        assert RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_forward_migration_preserves_the_last_0009_settings_edit(ctx, commit):
    from nonconformance.models import CapaSettings

    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        executor = MigrationExecutor(connection)
        executor.migrate(PREVIOUS)
        previous_settings = executor.loader.project_state(PREVIOUS).apps.get_model(
            "nonconformance", "CapaSettings"
        )
        previous_settings.objects.create(pk=1, risk_levels=["Original"], revision=2)
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                previous_settings.objects.filter(pk=1).update(risk_levels=["Revised"], revision=3)
                # Only 0010 is racing the edit. Restore subsequent schema changes
                # outside the worker's bounded wait.
                pid, future = submit(pool, at_0010)
                assert wait_until_finished_or_blocked(pid, future) == "blocked"
                transaction.set_rollback(not commit)
            future.result(timeout=20)
        MigrationExecutor(connection).migrate(leaves)
        migrated = CapaSettings.objects.get()
        assert migrated.recurrence_watch_days is None and not RecurrenceWatch.objects.exists()
        assert (migrated.revision, migrated.risk_levels) == (
            (3, ["Revised"]) if commit else (2, ["Original"])
        )
    finally:
        MigrationExecutor(connection).migrate(leaves)
