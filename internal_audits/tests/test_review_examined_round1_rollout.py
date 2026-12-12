"""Actual 1ee9c7e signing services sharing a schema with 2450610 during deployment."""

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core import signoffs
from core.models import SignOff
from internal_audits import services
from internal_audits.tests.conftest import PASSWORD, fresh, go, prepare_and_sign
from internal_audits.tests.test_examined import add
from internal_audits.tests.test_examined_files import add as add_file
from nonconformance.signing import facts_digest

pytestmark = pytest.mark.django_db


@pytest.fixture(scope="module")
def previous_services():
    """The old signing implementation with the shared model fields and dependencies.
    Adopted (round 1), adapted: CI checks out one commit, so the 1ee9c7e functions are copied in
    internal_audits/tests/previous_release.py rather than read from Git."""
    from internal_audits.tests import previous_release

    return previous_release


def sign_as_previous_worker(previous, phase, audit, signer):
    # The 1ee9c7e views pass the digest of these functions' result, the revision read on
    # that page and the password hash accepted by the form.
    assert signer.check_password(PASSWORD)
    audit = fresh(audit)
    args = dict(
        actor=signer, audit=audit, expected_revision=audit.revision, password_hash=signer.password
    )
    if phase == "report":
        args["shown_digest"] = facts_digest(previous.report_facts(audit), signer)
        return previous.sign_report(**args, summary="Synthetic shift handover reviewed.")
    report = previous.report_sign_off(audit)
    args["shown_digest"] = facts_digest(previous.acknowledgement_facts(audit, report), signer)
    return previous.acknowledge(**args)


@pytest.mark.parametrize("phase", ["report", "acknowledgement"])
def test_an_old_worker_cannot_commit_a_signature_that_omits_new_evidence(
    previous_services, phase, running, sup, aud, manager, make_ticket
):
    ticket = make_ticket()
    add(aud, running, number=ticket.number)
    (file,) = add_file(aud, running)
    signer = sup
    if phase == "acknowledgement":
        prepare_and_sign(sup, running, summary="Synthetic shift handover reviewed.")
        go(services.withdraw_file, sup, running, audit_file=file, reason="Replaced ledger.")
        signer = manager

    prior = fresh(running)
    signatures = SignOff.objects.filter(record_type=services.SIGNED_RECORD, record_id=prior.pk)
    existing_ids = set(signatures.values_list("pk", flat=True))
    # A stale worker may refuse the signing and leave it available on an upgraded worker.
    try:
        with transaction.atomic():
            sign_as_previous_worker(previous_services, phase, prior, signer)
    except ValidationError, DatabaseError:
        assert fresh(running).status == prior.status
        assert set(signatures.values_list("pk", flat=True)) == existing_ids
        return
    signature = signatures.exclude(pk__in=existing_ids).get()
    assert signoffs.intact(signature)
    signed = signoffs.signed(signature)["record"]
    actual = (
        [record["number"] for record in signed.get("examined", [])],
        [(entry["sha256"], entry["withdrawn"]) for entry in signed.get("files", [])],
    )
    expected = ([ticket.number], [(file.sha256, phase == "acknowledgement")])
    assert actual == expected, f"Committed {phase} omitted the examined ticket and file"


@pytest.mark.django_db(transaction=True)
def test_genuine_pre_upgrade_report_keeps_its_checksum_when_acknowledged(
    previous_services, running, sup, manager
):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("internal_audits", "0001_initial")])
        assert "internal_audits_examinedrecord" not in connection.introspection.table_names()
        with previous_services.pre_laboratory_worker():
            reported = sign_as_previous_worker(previous_services, "report", running, sup)
        report = previous_services.report_sign_off(reported)
        assert "examined" not in signoffs.signed(report)["record"]
        assert signoffs.intact(report)
        checksum, content = report.checksum, report.content
    finally:
        MigrationExecutor(connection).migrate(latest)

    closed = go(
        services.acknowledge, manager, reported, reason="I have reviewed the approved report."
    )
    acknowledgement = SignOff.objects.get(pk=closed.acknowledgement_sign_off_id)
    facts = signoffs.signed(acknowledgement)["record"]
    assert closed.status == "closed" and signoffs.intact(acknowledgement)
    assert facts["examined"] == facts["files"] == []
    assert facts["report"]["sign_off_id"] == report.pk
    assert facts["report"]["checksum"] == checksum
    assert fresh(report).content == content and signoffs.intact(fresh(report))
