"""Ordinary changes that share the PostgreSQL schema with a migration reversal."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core import signoffs
from core.models import SignOff
from internal_audits import services
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.test_examined import add, capa, nc, record_args  # noqa: F401
from internal_audits.tests.test_examined_files import add as add_file
from internal_audits.tests.test_review_examined_round1_database import downgrade
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("kind", ["ticket", "nc", "capa", "document", "record", "file"])
def test_reversal_preserves_the_first_committed_listing(
    running, aud, request, kind, make_ticket, make_document, lis
):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                if kind == "file":
                    (row,) = add_file(aud, running)
                elif kind == "record":
                    row = go(
                        services.link_examined_record,
                        aud,
                        running,
                        **record_args(lis),
                        reason="Cite the external evidence.",
                    )
                elif kind == "document":
                    row = add(aud, running, kind, make_document().number)
                elif kind == "ticket":
                    row = add(aud, running, kind, make_ticket().number)
                else:
                    row = add(aud, running, "quality", request.getfixturevalue(kind).number)
                pid, reversal = submit(pool, downgrade)
                assert wait_until_finished_or_blocked(pid, reversal) == "blocked"
            error = reversal.exception(timeout=20)
            assert isinstance(error, DatabaseError) and "cannot be reversed" in str(error)
            assert fresh(row).audit_id == running.pk
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.parametrize("phase", ["report", "acknowledgement"])
def test_reversal_with_no_evidence_preserves_a_signing_in_progress(running, sup, manager, phase):
    if phase == "acknowledgement":
        prepare_and_sign(sup, running, summary="Synthetic shift review.")
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                if phase == "report":
                    signed = prepare_and_sign(sup, running, summary="Synthetic review.")
                    signature_id = signed.report_sign_off_id
                else:
                    signed = go(
                        services.acknowledge,
                        manager,
                        running,
                        reason="I have reviewed the approved report.",
                    )
                    signature_id = signed.acknowledgement_sign_off_id
                pid, reversal = submit(pool, downgrade)
                assert wait_until_finished_or_blocked(pid, reversal) == "blocked"
            reversal.result(timeout=20)
    finally:
        MigrationExecutor(connection).migrate(latest)
    receipt = SignOff.objects.get(pk=signature_id)
    facts = signoffs.signed(receipt)["record"]
    assert signoffs.intact(receipt) and facts["examined"] == facts["files"] == []
    assert getattr(fresh(running), f"{phase}_sign_off_id") == receipt.pk


def test_reversal_waits_for_the_audit_before_locking_out_its_evidence_reads(running, sup):
    # Stop at the first lock shared by signing and adding evidence. Inspect what the
    # reverser holds while it waits. Release the audit normally on an empty database.
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                services._lock(sup, running, running.revision)
                pid, reversal = submit(pool, downgrade)
                assert wait_until_finished_or_blocked(pid, reversal) == "blocked"
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT c.relname, l.mode FROM pg_locks l
                        JOIN pg_class c ON c.oid = l.relation
                        WHERE l.pid = %s AND l.granted AND l.mode = 'AccessExclusiveLock'
                          AND c.relname IN ('internal_audits_examinedrecord',
                                            'internal_audits_auditfile')
                        ORDER BY c.relname
                        """,
                        [pid],
                    )
                    held = cursor.fetchall()
            reversal.result(timeout=20)
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert held == [], f"The reverser blocked this audit's next evidence read: {held}"
