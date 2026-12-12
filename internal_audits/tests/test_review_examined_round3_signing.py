"""Current and historical signature receipts and their audit lifecycle transitions."""

from contextlib import nullcontext
from itertools import chain
from unittest import mock

import pytest
from django.core import serializers
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core import signoffs
from core.models import SignOff
from internal_audits import services
from internal_audits.models import Audit
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.test_review_examined_round1_database import downgrade
from internal_audits.tests.test_review_examined_round1_rollout import (
    previous_services as previous_services,
)
from internal_audits.tests.test_review_examined_round1_rollout import sign_as_previous_worker

pytestmark = pytest.mark.django_db


def accepted(receipt, target_id, meaning):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT internal_audits_signs_examined(%s, %s, %s)", [receipt.pk, target_id, meaning]
        )
        return cursor.fetchone()[0]


def test_receipt_predicate_distinguishes_genuine_signatures(
    closed_audit, make_audit, make_document, manager, sup
):
    second = make_audit(title="Synthetic dispatch review")
    go(
        services.state_independence,
        sup,
        second,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, second, reason="The audit team is ready to begin.")
    prepare_and_sign(sup, second, summary="Dispatch notes checked.")
    second = go(
        services.acknowledge, manager, second, reason="I have reviewed the approved report."
    )
    make_document()
    document_receipt = SignOff.objects.get(record_type="documents.version")
    assert signoffs.intact(document_receipt)
    assert not accepted(document_receipt, document_receipt.record_id, document_receipt.meaning)
    for audit, other in ((closed_audit, second), (second, closed_audit)):
        for receipt_id in (audit.report_sign_off_id, audit.acknowledgement_sign_off_id):
            receipt = SignOff.objects.get(pk=receipt_id)
            for meaning in ("approved", "acknowledged", "reviewed"):
                assert accepted(receipt, audit.pk, meaning) == (receipt.meaning == meaning)
                assert not accepted(receipt, other.pk, meaning)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("generation", ["current", "previous"])
@pytest.mark.parametrize("stage", ["report", "acknowledgement"])
def test_inserting_a_saved_audit_checks_its_original_receipts(
    make_audit, manager, sup, sup2, previous_services, generation, stage
):
    # Take the actual audit and sign-off rows from the requested release. A savepoint
    # leaves their primary keys free so the Django fixture reader really uses INSERT.
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        if generation == "previous":
            downgrade()
        # On the 0001 schema the audit is planned as that release's worker records it: its plan
        # has no programme items (migration 0003), so the event leaves them out.
        previous_plan = mock.patch.object(services, "plan_payload", previous_services.plan_payload)
        with (
            transaction.atomic(),
            previous_plan if generation == "previous" else nullcontext(),
            previous_services.pre_laboratory_worker()
            if generation == "previous"
            else nullcontext(),
        ):
            audit = make_audit()
            go(
                services.state_independence,
                sup,
                audit,
                reason="The work selected is outside my responsibilities.",
            )
            go(services.start, sup, audit, reason="The audit team is ready to begin.")
            if generation == "previous":
                sign_as_previous_worker(previous_services, "report", audit, sup)
                if stage == "acknowledgement":
                    sign_as_previous_worker(previous_services, stage, audit, manager)
            else:
                prepare_and_sign(sup, audit, summary="Synthetic dispatch complete.", signer=sup2)
                if stage == "acknowledgement":
                    go(
                        services.acknowledge,
                        manager,
                        audit,
                        reason="I have reviewed the approved report.",
                    )
            saved = fresh(audit)
            receipts = list(signoffs.for_record(services.SIGNED_RECORD, saved.pk))
            fixture = serializers.serialize("python", chain(receipts, [saved]))
            transaction.set_rollback(True)
    finally:
        if generation == "previous":
            MigrationExecutor(connection).migrate(latest)
    assert not Audit.objects.filter(pk=saved.pk).exists()
    *receipt_rows, audit_row = serializers.deserialize("python", fixture)
    for row in receipt_rows:
        row.save()
        assert signoffs.intact(fresh(row.object))
    if generation == "previous":
        with pytest.raises(DatabaseError, match="signs this audit"), transaction.atomic():
            audit_row.save()
        assert not Audit.objects.filter(pk=saved.pk).exists()
    else:
        audit_row.save()
        restored = fresh(saved)
        assert restored.status == saved.status
        assert restored.report_sign_off_id == saved.report_sign_off_id
        assert restored.acknowledgement_sign_off_id == saved.acknowledgement_sign_off_id


@pytest.mark.django_db(transaction=True)
def test_both_steps_already_written_before_0002_survive_upgrade(
    running, manager, sup, previous_services
):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        downgrade()
        with previous_services.pre_laboratory_worker():
            sign_as_previous_worker(previous_services, "report", running, sup)
            closed = sign_as_previous_worker(previous_services, "acknowledgement", running, manager)
        receipts = list(signoffs.for_record(services.SIGNED_RECORD, closed.pk))
        assert [item.meaning for item in receipts] == ["approved", "acknowledged"]
        before = [(item.pk, item.content, item.checksum) for item in receipts]
    finally:
        MigrationExecutor(connection).migrate(latest)
    restored = fresh(closed)
    assert restored.status == "closed"
    assert [restored.report_sign_off_id, restored.acknowledgement_sign_off_id] == [
        item.pk for item in receipts
    ]
    after = list(signoffs.for_record(services.SIGNED_RECORD, closed.pk))
    assert [(item.pk, item.content, item.checksum) for item in after] == before
    assert all(signoffs.intact(item) for item in after)
