"""The reopening trigger and an interrupted maintenance reversal."""

from datetime import timedelta

import pytest
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor

from nonconformance.models import CapaSettings, RecurrenceWatch
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import fresh, watched
from nonconformance.tests.test_recurrence_round1_fixes import raw_reopen
from nonconformance.tests.test_review_recurrence_round1_upgrade import PREVIOUS

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("offset", [-1, 0, 1], ids=["last-microsecond", "cutoff", "after-cutoff"])
def test_trigger_uses_one_read_for_the_exact_end_it_writes(ctx, offset):
    watched(ctx)
    first = ctx.watch.ends_at + timedelta(microseconds=offset)
    with connection.cursor() as cursor:
        cursor.execute("CREATE SCHEMA round4_clock")
        cursor.execute("CREATE SEQUENCE round4_clock.reads")
        cursor.execute("SELECT set_config('round4.first', %s, true)", [first.isoformat()])
        cursor.execute("""
            CREATE FUNCTION round4_clock.clock_timestamp() RETURNS timestamptz
            LANGUAGE sql VOLATILE AS $$
                SELECT current_setting('round4.first')::timestamptz +
                    (nextval('round4_clock.reads') - 1) * interval '1 microsecond'
            $$
        """)
        cursor.execute("SET LOCAL search_path TO round4_clock, pg_catalog, public")
        raw_reopen(ctx.capa)
        cursor.execute("SELECT last_value, is_called FROM round4_clock.reads")
        assert cursor.fetchone() == (1, True)
    end = fresh(ctx.watch)
    assert not fresh(ctx.capa).is_closed
    assert end.ended_by_id is None and end.ended_at == (first if offset < 0 else None)


def recurrence_triggers():
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT tgname FROM pg_trigger
            WHERE NOT tgisinternal AND tgname IN (
                'nonconformance_recurrence_watch_history',
                'nonconformance_possible_recurrence_history',
                'nonconformance_capa_reopen_ends_watch'
            )
        """)
        return {name for (name,) in cursor.fetchall()}


@pytest.mark.django_db(transaction=True)
def test_interrupted_maintenance_reversal_restores_guards_and_can_be_retried(ctx):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    applied = ("nonconformance", "0010_recurrence_watch")
    expected = recurrence_triggers()
    assert len(expected) == 3
    CapaSettings.objects.create(pk=1, risk_levels=["Bench review"], revision=2)
    interrupted = []

    def interrupt_after_dropping_trigger(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if "DROP TRIGGER nonconformance_capa_reopen_ends_watch" in str(sql):
            interrupted.append(True)
            # A real PostgreSQL error after transactional DDL. No application traffic is running.
            execute("SELECT 1 / 0", None, False, context)
        return result

    try:
        with (
            pytest.raises(DatabaseError) as error,
            connection.execute_wrapper(interrupt_after_dropping_trigger),
        ):
            MigrationExecutor(connection).migrate(PREVIOUS)
        assert error.value.__cause__.sqlstate == "22012" and interrupted
        assert applied in MigrationExecutor(connection).recorder.applied_migrations()
        assert recurrence_triggers() == expected
        assert CapaSettings.objects.get().risk_levels == ["Bench review"]
        MigrationExecutor(connection).migrate(PREVIOUS)
        assert (
            not recurrence_triggers()
            and RecurrenceWatch._meta.db_table not in connection.introspection.table_names()
        )
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert recurrence_triggers() == expected
    row = CapaSettings.objects.get()
    assert (row.risk_levels, row.revision, row.recurrence_watch_days) == (["Bench review"], 2, None)
    watched(ctx)
    raw_reopen(ctx.capa)
    assert fresh(ctx.watch).ended_at is not None
