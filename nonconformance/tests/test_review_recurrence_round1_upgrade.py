"""Independent PostgreSQL checks of recurrence history, migration 0010 and the demo lifecycle."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core import signoffs
from core.models import AuditEvent, SignOffMeaning
from jobs.models import Notice
from nonconformance import capa_selectors, capa_services, recurrence
from nonconformance.models import (
    Capa,
    CapaClosing,
    CapaSettings,
    PossibleRecurrence,
    RecurrenceWatch,
)
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    cur,
    legacy_facts,
    prepare,
    raise_nc,
    reopen,
    set_days,
    watched,
)

pytestmark = pytest.mark.django_db
PREVIOUS = [("nonconformance", "0009_trends")]
# The migrations that came after 0010 (the CAPA origin for audit findings and the internal audits
# app that depends on it) are unapplied before a race, so that the race reverses 0010 alone, as
# when these tests were adopted: reversing them inside the race outran its deadline on a slow
# machine.
AFTER_0010 = [("internal_audits", None), ("nonconformance", "0010_recurrence_watch")]


def at_0010():
    MigrationExecutor(connection).migrate(AFTER_0010)


HISTORY_TABLES = {RecurrenceWatch._meta.db_table, PossibleRecurrence._meta.db_table}


def run_sql(statement, params):
    with connection.cursor() as cursor:
        cursor.execute(statement, params)


@pytest.mark.parametrize("record", ["watch", "mark"])
def test_audited_recurrence_ids_continue_to_locate_the_original_record(ctx, record):  # noqa: F811
    watched(ctx)
    if record == "watch":
        event = AuditEvent.objects.get(action="capa.recurrence_watch_started")
        original_id = event.after["watch_id"]
        model = RecurrenceWatch
    else:
        raise_nc(ctx.tech)
        event = AuditEvent.objects.get(action="nonconformance.possible_recurrence")
        original_id = event.after["possible_recurrence_id"]
        assert Notice.objects.get(topic=recurrence.TOPIC).object_id == original_id
        model = PossibleRecurrence
    try:
        with transaction.atomic():
            run_sql(
                f"UPDATE {model._meta.db_table} SET id = %s WHERE id = %s",
                [original_id + 100, original_id],
            )
            connection.check_constraints()
    except DatabaseError:
        pass
    assert model.objects.filter(pk=original_id).exists(), (
        f"{event.action} no longer identifies its {record} after a primary-key update"
    )


def test_sql_keeps_a_signed_watch_and_its_decided_mark(ctx):  # noqa: F811
    watched(ctx)
    nc = raise_nc(ctx.tech)
    mark = PossibleRecurrence.objects.get(nonconformance=nc)
    recurrence.decide(
        actor=ctx.agent, mark=mark, expected_revision=1, decision="recurrence", note="Same step."
    )
    reopen(ctx)
    for stmt, pk, error in (
        (
            "UPDATE nonconformance_recurrencewatch SET ends_on = ends_on + 1 WHERE id = %s",
            ctx.watch.pk,
            "cannot be changed",
        ),
        (
            "UPDATE nonconformance_recurrencewatch "
            "SET ended_at = NULL, ended_by_id = NULL WHERE id = %s",
            ctx.watch.pk,
            "recorded once",
        ),
        (
            "UPDATE nonconformance_possiblerecurrence SET source = 'other' WHERE id = %s",
            mark.pk,
            "cannot be changed",
        ),
        (
            "UPDATE nonconformance_possiblerecurrence SET decision_note = 'Different.' "
            "WHERE id = %s",
            mark.pk,
            "recorded once",
        ),
        (
            "DELETE FROM nonconformance_recurrencewatch WHERE id = %s",
            ctx.watch.pk,
            "cannot be deleted",
        ),
        (
            "DELETE FROM nonconformance_possiblerecurrence WHERE id = %s",
            mark.pk,
            "cannot be deleted",
        ),
    ):
        with pytest.raises(DatabaseError, match=error), transaction.atomic():
            run_sql(stmt, [pk])
    assert RecurrenceWatch.objects.get().ended_by_id == ctx.lead.pk
    assert PossibleRecurrence.objects.get().decision_note == "Same step."


@pytest.mark.django_db(transaction=True)
def test_legacy_signed_closing_and_settings_survive_a_schema_round_trip(ctx, client):  # noqa: F811
    prepare(ctx, ("Synthetic receiving", "internal"), legacy=True)
    capa = cur(ctx)
    facts = legacy_facts(capa_services.closing_facts(capa))
    note = "Closed on the preceding release."
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(PREVIOUS)
        assert not HISTORY_TABLES.intersection(connection.introspection.table_names())
        with transaction.atomic():
            run_sql(
                "INSERT INTO nonconformance_capasettings "
                "(id, risk_levels, root_cause_methods, revision) VALUES (1, %s, %s, 7)",
                ['["Synthetic risk"]', '["Synthetic method"]'],
            )
            signature = signoffs.sign(
                signer=ctx.lead2,
                meaning=SignOffMeaning.APPROVED,
                record_type="nonconformance.capa",
                record_id=capa.pk,
                facts={**facts, "closing": {"number": 1, "note": note}},
            )
            CapaClosing.objects.create(capa=capa, number=1, sign_off_id=signature.pk)
            Capa.objects.filter(pk=capa.pk).update(
                status="closed",
                closed_at=signature.signed_at,
                closed_by=ctx.lead2,
                closure_note=note,
            )
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert HISTORY_TABLES <= set(connection.introspection.table_names())
    restored = CapaSettings.objects.get()
    assert (restored.risk_levels, restored.root_cause_methods, restored.revision) == (
        ["Synthetic risk"],
        ["Synthetic method"],
        7,
    )
    assert restored.recurrence_watch_days is None
    [closing] = capa_selectors.closings(capa)
    assert closing.intact and closing.sign_off.checksum == signature.checksum
    assert closing.sign_off.content == signature.content
    assert "recurrence_watch" not in closing.signed
    assert not RecurrenceWatch.objects.exists()
    client.force_login(ctx.tech)
    response = client.get(reverse("nonconformance:capa-detail", args=[capa.pk]))
    assert response.status_code == 200
    assert (
        note in response.content.decode()
        and "closed before watches existed" in response.content.decode()
    )


@pytest.mark.django_db(transaction=True)
def test_ended_watch_alone_prevents_reversal_and_the_guards_still_work(ctx):  # noqa: F811
    watched(ctx, legacy=True)
    reopen(ctx)
    set_days(ctx, None)
    assert RecurrenceWatch.objects.get().ended_at and not PossibleRecurrence.objects.exists()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="0010 cannot be reversed"):
            MigrationExecutor(connection).migrate(PREVIOUS)
        with pytest.raises(DatabaseError, match="cannot be deleted"), transaction.atomic():
            run_sql("DELETE FROM nonconformance_recurrencewatch WHERE id = %s", [ctx.watch.pk])
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db(transaction=True)
def test_reverse_sees_the_first_period_committed_while_it_is_waiting(ctx):  # noqa: F811
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    backends = Queue()

    def reverse_in_own_connection():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                backends.put(cursor.fetchone()[0])
            MigrationExecutor(connection).migrate(PREVIOUS)
        finally:
            connection.close()

    try:
        at_0010()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                set_days(ctx, 2)
                migration = pool.submit(reverse_in_own_connection)
                pid = backends.get(timeout=10)
                deadline = monotonic() + 10
                with connection.cursor() as cursor:
                    while monotonic() < deadline:
                        cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                        if cursor.fetchone()[0]:
                            break
                        if migration.done():
                            migration.result()
                            pytest.fail(
                                "The migration completed while the new period was uncommitted"
                            )
                        sleep(0.025)
                    else:
                        pytest.fail("The migration did not reach the settings writer")
            with pytest.raises(DatabaseError, match="0010 cannot be reversed"):
                migration.result(timeout=15)
        assert CapaSettings.objects.get().recurrence_watch_days == 2
    finally:
        MigrationExecutor(connection).migrate(leaves)


def demo_recurrence():
    watch = RecurrenceWatch.objects.select_related("capa").get()
    mark = PossibleRecurrence.objects.select_related("nonconformance").get()
    [closing] = capa_selectors.closings(watch.capa)
    notice = Notice.objects.get(topic=recurrence.TOPIC)
    assert watch.period_days == CapaSettings.objects.get().recurrence_watch_days == 180
    assert closing.intact and closing.signed["recurrence_watch"]["days"] == 180
    assert watch.started_at == closing.sign_off.signed_at
    assert watch.capa.is_closed and watch.ended_at is None
    assert mark.is_waiting and mark.watch_id == watch.pk
    assert watch.started_at < mark.nonconformance.raised_at
    assert mark.nonconformance.raised_at < watch.started_at + timedelta(days=watch.period_days)
    assert notice.object_id == mark.pk and notice.recipient_id == watch.capa.owner_id
    assert notice.reference == watch.capa.number
    return (
        watch.capa.title,
        watch.pairs,
        mark.nonconformance.title,
        mark.area,
        mark.source,
        sorted(
            AuditEvent.objects.filter(action__contains="recurrence").values_list(
                "action", flat=True
            )
        ),
    )


def test_fresh_seed_repeat_seed_and_reset_restore_one_waiting_mark(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-review-demo-password")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "synthetic-review-separate-admin-password")
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    output = StringIO()
    assert not RecurrenceWatch.objects.exists() and not CapaSettings.objects.exists()
    call_command("seed_demo", stdout=output, verbosity=0)
    original = demo_recurrence()
    demo_ids = (RecurrenceWatch.objects.get().pk, PossibleRecurrence.objects.get().pk)
    call_command("seed_demo", stdout=output, verbosity=0)
    assert demo_recurrence() == original
    assert (RecurrenceWatch.objects.get().pk, PossibleRecurrence.objects.get().pk) == demo_ids
    mark = PossibleRecurrence.objects.select_related("watch__capa__owner").get()
    recurrence.decide(
        actor=mark.watch.capa.owner,
        mark=mark,
        expected_revision=1,
        decision="not_recurrence",
        note="Synthetic visitor decision.",
    )
    call_command("reset_demo", interactive=False, stdout=output, verbosity=0)
    assert demo_recurrence() == original
    assert not AuditEvent.objects.filter(action__endswith="recurrence_decided").exists()
