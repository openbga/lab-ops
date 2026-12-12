"""The installed audit-status helper as signatures and valid open-audit work commit."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import SignOff
from internal_audits import services
from internal_audits.models import Audit, AuditStatus
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db(transaction=True)


def reported(audit_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT internal_audits_reported(%s)", [audit_id])
        return cursor.fetchone()[0]


def ready(make_audit, lead):
    audit = make_audit(lead=lead)
    go(
        services.state_independence,
        lead,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    return go(services.start, lead, audit, reason="The audit team is ready to begin.")


def sign(audit, lead):
    return prepare_and_sign(fresh(lead), audit, summary="Synthetic handover reviewed.")


@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
def test_guard_waiting_for_signing_reads_the_final_report_state(make_audit, sup, rollback):
    audit = ready(make_audit, sup)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            sign(audit, sup)
            pid, reader = submit(pool, partial(reported, audit.pk))
            assert wait_until_finished_or_blocked(pid, reader) == "blocked"
            transaction.set_rollback(rollback)
        assert reader.result(timeout=15) is (not rollback)
    assert fresh(audit).is_reported is (not rollback)
    assert SignOff.objects.filter(
        record_type=services.SIGNED_RECORD, record_id=audit.pk
    ).count() == (0 if rollback else 1)


def test_compatible_status_reads_finish_but_signing_waits_for_the_read(make_audit, sup):
    audit = ready(make_audit, sup)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert reported(audit.pk) is False
            pid, peer_read = submit(pool, partial(reported, audit.pk))
            assert wait_until_finished_or_blocked(pid, peer_read) == "finished"
            assert peer_read.result(timeout=15) is False

            pid, signature = submit(pool, partial(sign, audit, sup))
            assert wait_until_finished_or_blocked(pid, signature) == "blocked"
        assert signature.result(timeout=15).status == AuditStatus.REPORTED
    assert reported(audit.pk) is True


def test_an_open_audits_status_read_allows_another_audits_checklist_edit(make_audit, sup):
    held = make_audit()
    other = make_audit()
    with ThreadPoolExecutor(1) as pool, transaction.atomic():
        assert reported(held.pk) is False
        pid, edit = submit(
            pool,
            partial(
                go,
                services.add_questions,
                sup,
                other,
                questions="Was the handover checked?",
                reason="Check the remaining shift.",
            ),
        )
        assert wait_until_finished_or_blocked(pid, edit) == "finished"
        (question,) = edit.result(timeout=15)
    assert question.audit_id == other.pk
    assert fresh(other).revision == other.revision + 1
    assert fresh(held).revision == held.revision


def helper_properties():
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT l.lanname, p.provolatile FROM pg_proc p
            JOIN pg_language l ON l.oid = p.prolang
            WHERE p.oid = to_regprocedure('internal_audits_reported(bigint)')
            """
        )
        return cursor.fetchone()


def test_empty_module_reversal_and_reapplication_restore_the_volatile_status_read():
    assert not Audit.objects.exists()
    assert helper_properties() == ("plpgsql", "v")
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("internal_audits", None)])
        assert helper_properties() is None
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert helper_properties() == ("plpgsql", "v")
