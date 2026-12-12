"""Licences and accreditations share the selected profile's history and staff access."""

from contextlib import closing
from dataclasses import replace
from datetime import date
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404

from accounts.acting import ACCESS_GATE, INT4
from attachments.inspection import inspect_bytes
from core import lab_profile
from core.concurrency import record_token
from core.models import AuditEvent, Lab, LabCertificate, LabCertificateFile
from jobs.models import JobSettings
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(staff):
    Lab.objects.create(name="Example laboratory")
    return staff("credential-admin", "admin")


@pytest.fixture
def other():
    return PerformingLaboratory.objects.create(name="Second laboratory", code="SECOND")


def credential(**kwargs):
    return LabCertificate(authority="Example Board", number="EX-22", **kwargs)


def upload(data=b"Example evidence"):
    return inspect_bytes("private-name.txt", data)


def test_named_owner_eligibility_is_rechecked_on_assignment(admin, staff, portal_user, client_org):
    owner = staff("specialist", "technical")
    portal = portal_user(client_org)
    unassigned = staff("former-supervisor", "supervisor")
    unassigned.groups.clear()
    automated = staff("rule-worker", "technical")
    JobSettings.objects.create(rule_account=automated)
    assert set(lab_profile.certificate_owners()) == {admin, owner}
    record, _ = lab_profile.save_certificate(
        actor=admin, instance=credential(kind="licence", owner=owner)
    )
    # The submitted account object can still say active after deactivation.
    type(owner).objects.filter(pk=owner.pk).update(is_active=False)
    for invalid in (owner, portal, unassigned, automated):
        with pytest.raises(ValidationError, match="active member"):
            lab_profile.save_certificate(actor=admin, instance=credential(owner=invalid))
    record.program = "Example scope"
    lab_profile.save_certificate(actor=admin, instance=record, reason="Correct scope")
    assert LabCertificate.objects.get().owner_id == owner.pk
    record.owner = None
    lab_profile.save_certificate(actor=admin, instance=record, reason="Reassignment pending")
    assert LabCertificate.objects.get().owner_id is None
    with pytest.raises(ValidationError, match="valid choice"):
        lab_profile.save_certificate(actor=admin, instance=credential(kind="unknown"))


@pytest.mark.django_db(transaction=True)
def test_assignment_holds_owner_access_through_commit(admin, staff):
    owner = staff("assigned", "technical")
    # Deactivating the owner or removing a role takes this gate exclusively.
    with closing(connection.copy()) as second, second.cursor() as cursor:

        def can_revoke():
            cursor.execute(
                "SELECT pg_try_advisory_xact_lock(%s, %s)", (ACCESS_GATE, owner.pk % INT4)
            )
            return cursor.fetchone()[0]

        with transaction.atomic():
            lab_profile.save_certificate(actor=admin, instance=credential(owner=owner))
            assert not can_revoke()
        assert can_revoke()


def test_history_keeps_both_files_after_replacement_and_removal(admin, staff, other):
    reader = staff("reader", "account_manager")
    original, replacement = upload(), upload(b"New evidence")
    record, _ = lab_profile.save_certificate(
        actor=admin,
        laboratory_id=other.pk,
        instance=credential(kind="accreditation", owner=reader),
        files=iter([original]),
    )
    first = record.evidence_id
    assert record.evidence.uploaded_by == admin
    rows = lab_profile.certificates_with_state(date(2026, 12, 1), laboratory_id=other.pk)
    assert rows[0].owner == reader
    assert "data" in rows[0].evidence.get_deferred_fields()
    assert "data" in LabCertificate.objects.get().evidence.get_deferred_fields()
    record, changed = lab_profile.save_certificate(
        actor=admin,
        laboratory_id=other.pk,
        instance=record,
        files=[replacement],
        reason="  Reissued  ",
    )
    assert changed and record.evidence_id != first
    lab_profile.remove_certificate(
        actor=admin, laboratory_id=other.pk, pk=record.pk, reason="  Retired  "
    )
    assert not LabCertificate.objects.exists()
    removed, edited, added = lab_profile.history(laboratory_id=other.pk)
    assert not lab_profile.history()
    assert added.after["kind"] == "accreditation" and added.after["owner"] == reader.pk
    assert edited.before == added.after and edited.after == removed.before
    assert (edited.reason, removed.reason) == ("Reissued", "Retired")
    for event, item, pk in ((added, original, first), (edited, replacement, record.evidence_id)):
        assert event.after["evidence"] == pk
        facts = {"size": item.size, "content_type": item.content_type, "sha256": item.sha256}
        assert event.after["file"] == facts
        response = lab_profile.download_certificate(
            actor=reader, laboratory_id=other.pk, file_id=pk
        )
        assert response.content == item.data
        assert (
            response["Content-Disposition"]
            == f'attachment; filename="laboratory-credential-{pk}.txt"'
        )
        assert response["Cache-Control"] == "private, no-store"
        event = AuditEvent.objects.get(
            action="lab.certificate_file_downloaded", actor=reader, object_id=str(pk)
        )
        assert event.after == {"laboratory": other.pk, **facts}
    audit = str(list(AuditEvent.objects.values()))
    assert original.name not in audit and original.data.decode() not in audit


def test_files_cannot_be_cleared_or_linked_from_elsewhere(admin, other):
    source, _ = lab_profile.save_certificate(
        actor=admin, laboratory_id=other.pk, instance=credential(), files=[upload()]
    )
    record, _ = lab_profile.save_certificate(
        actor=admin, instance=credential(evidence=source.evidence)
    )
    assert record.evidence_id is None
    record, _ = lab_profile.save_certificate(
        actor=admin, instance=record, files=[upload()], reason="Add evidence"
    )
    file_id = record.evidence_id
    assert file_id != source.evidence_id
    for evidence in (None, source.evidence):
        record.evidence = evidence
        _, changed = lab_profile.save_certificate(actor=admin, instance=record)
        assert not changed and record.evidence_id == file_id
    assert LabCertificate.objects.get(pk=record.pk).evidence_id == file_id
    assert not lab_profile.save_certificate(actor=admin, instance=record, files=[upload()])[1]
    assert LabCertificateFile.objects.count() == 2


def test_file_access_checks_current_staff_and_selected_laboratory(
    admin, staff, other, portal_user, client_org
):
    record, _ = lab_profile.save_certificate(actor=admin, instance=credential(), files=[upload()])
    reader = staff("former-reader", "technical")
    reader.groups.clear()
    for denied in (None, reader, portal_user(client_org)):
        with pytest.raises(PermissionDenied):
            lab_profile.download_certificate(
                actor=denied, laboratory_id=record.laboratory_id, file_id=record.evidence_id
            )
    with pytest.raises(Http404):
        lab_profile.download_certificate(
            actor=admin, laboratory_id=other.pk, file_id=record.evidence_id
        )
    with patch("core.lab_profile.record_event", side_effect=RuntimeError("audit failed")):
        with pytest.raises(RuntimeError, match="audit failed"):
            lab_profile.download_certificate(
                actor=admin, laboratory_id=record.laboratory_id, file_id=record.evidence_id
            )
    assert not AuditEvent.objects.filter(action="lab.certificate_file_downloaded").exists()


def test_only_one_file_reinspected_from_its_bytes(admin, settings):
    item = upload()
    for files in ([item, item], [replace(item, data=b"")]):
        with pytest.raises(ValidationError) as error:
            lab_profile.save_certificate(actor=admin, instance=credential(), files=files)
        assert "files" in error.value.message_dict
    assert not LabCertificateFile.objects.exists()
    assert not AuditEvent.objects.exists()
    bad_metadata = replace(
        item, size=1, sha256="0" * 64, extension="pdf", content_type="application/pdf"
    )
    record, _ = lab_profile.save_certificate(
        actor=admin, instance=credential(), files=[bad_metadata]
    )
    assert record.evidence.size == item.size and record.evidence.sha256 == item.sha256
    assert record.evidence.extension == "txt" and record.evidence.content_type == "text/plain"
    settings.ATTACHMENT_MAX_FILE_BYTES = 1
    with pytest.raises(ValidationError, match="larger"):
        lab_profile.save_certificate(actor=admin, instance=credential(), files=[item])


def test_stale_edits_reasons_and_audit_failure_leave_no_files_behind(admin):
    record, _ = lab_profile.save_certificate(actor=admin, instance=credential())
    opened = record_token(record)
    with pytest.raises(ValidationError, match="reason"):
        lab_profile.save_certificate(actor=admin, instance=record, files=[upload()], reason="  ")
    with pytest.raises(ValidationError, match="reason"):
        lab_profile.remove_certificate(actor=admin, pk=record.pk)
    with patch("core.lab_profile.record_event", side_effect=RuntimeError("audit failed")):
        with pytest.raises(RuntimeError):
            lab_profile.save_certificate(
                actor=admin, instance=record, files=[upload()], reason="Add evidence"
            )
    assert not LabCertificateFile.objects.exists()
    assert LabCertificate.objects.get().evidence_id is None
    record, _ = lab_profile.save_certificate(
        actor=admin, instance=record, files=[upload()], reason="Add evidence", expected_state=opened
    )
    with pytest.raises(ValidationError, match="changed after"):
        lab_profile.save_certificate(
            actor=admin,
            instance=record,
            files=[upload(b"Different")],
            reason="Replace",
            expected_state=opened,
        )
    with pytest.raises(ValidationError, match="changed after"):
        lab_profile.remove_certificate(
            actor=admin, pk=record.pk, reason="Remove", expected_state=opened
        )
    assert LabCertificateFile.objects.count() == 1
    assert AuditEvent.objects.count() == 2


def test_database_keeps_historical_files_immutable(admin):
    record, _ = lab_profile.save_certificate(actor=admin, instance=credential(), files=[upload()])
    lab_profile.remove_certificate(actor=admin, pk=record.pk, reason="Retired")
    rows = LabCertificateFile.objects.filter(pk=record.evidence_id)
    for mutate in (lambda: rows.update(data=b"Changed"), rows.delete):
        with (
            pytest.raises(DatabaseError, match="cannot be updated or deleted"),
            transaction.atomic(),
        ):
            mutate()


@pytest.mark.django_db(transaction=True)
def test_migration_preserves_existing_entries_and_refuses_to_drop_new_information():
    previous = [("core", "0022_laboratory_profiles")]
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = MigrationExecutor(connection).migrate(previous).apps
        legacy = old.get_model("core", "LabCertificate")
        original = legacy.objects.create(
            laboratory_id=INITIAL_LABORATORY_ID, authority="Example", number="EX-1"
        )
        MigrationExecutor(connection).migrate(latest)
        legacy.objects.create(
            laboratory_id=INITIAL_LABORATORY_ID, authority="Example", number="EX-2"
        )
        assert (
            LabCertificate.objects.filter(kind="certificate", owner=None, evidence=None).count()
            == 2
        )
        LabCertificate.objects.filter(pk=original.pk).update(kind="licence")
        with pytest.raises(IrreversibleError, match="discard"):
            MigrationExecutor(connection).migrate(previous)
    finally:
        MigrationExecutor(connection).migrate(latest)
