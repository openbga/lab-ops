"""Private revisions, controlled exports and credential file access."""

from dataclasses import replace
from datetime import date
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from attachments import scan_job
from attachments.inspection import inspect_bytes
from attachments.models import ScanRequest
from core import history
from core.models import AuditEvent, LabModule, RecordRevision
from documents.services import laboratory_today
from documents.tests.test_reading_roles import retire
from training.personnel import evidence, selectors, services
from training.personnel.models import Credential, CredentialFile

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

FIELDS = {
    "kind": "certification",
    "name": "Dispatch coordination",
    "issuer": "Example Training Centre",
    "identifier": "EX-711",
    "issued_on": date(2025, 6, 12),
    "valid_until": None,
}
CREDENTIAL = "personnel_credential"
PERSONNEL = "personnel_file"
DOWNLOAD = "training.credential_file_downloaded"


@pytest.fixture
def upload():
    return inspect_bytes("private-original-name.txt", b"Unique evidence payload")


@pytest.fixture
def credential(admin, tech, upload):
    return services.add_credential(actor=admin, person=tech, files=[upload], **FIELDS)


@pytest.fixture
def assigned(admin, tech, lead):
    return services.set_supervisor(
        actor=admin, person=tech, supervisor=lead, expected_revision=0, reason="Team transfer."
    )


def _correct(actor, item, **changes):
    return services.update_credential(
        actor=actor, credential=item, expected_revision=item.revision, **(FIELDS | changes)
    )


def _download(actor, item, file_id):
    return evidence.download(
        actor=actor, person_id=item.person_id, credential_id=item.pk, file_id=file_id
    )


def test_only_one_reinspected_file_and_no_partial_saves(admin, tech, upload, settings):
    for files in ([upload, upload], [replace(upload, data=b"")]):
        with pytest.raises(ValidationError) as error:
            services.add_credential(actor=admin, person=tech, files=iter(files), **FIELDS)
        assert "files" in error.value.message_dict
    settings.ATTACHMENT_MAX_FILE_BYTES = upload.size - 1
    with pytest.raises(ValidationError):
        services.add_credential(actor=admin, person=tech, files=[upload], **FIELDS)
    assert not Credential.objects.exists()
    assert not CredentialFile.objects.exists()
    assert not AuditEvent.objects.filter(action="training.credential_added").exists()
    assert not RecordRevision.objects.filter(family=CREDENTIAL).exists()


def test_replacements_keep_both_files_and_attributed_revisions(
    admin, lead, tech, assigned, credential, upload
):
    first = credential.evidence_id
    assert "data" in Credential.objects.get().evidence.get_deferred_fields()
    assert (
        "data" in selectors.visible_credentials(tech, tech.pk).get().evidence.get_deferred_fields()
    )
    replacement = inspect_bytes("private-correction.txt", b"Replacement evidence")
    forged = replace(replacement, size=1, sha256=upload.sha256, content_type="text/html")
    corrected = _correct(lead, credential, files=[forged], reason="Clearer copy.")
    second = corrected.evidence_id
    assert second != first
    assert corrected.evidence.uploaded_by == lead
    removed = _correct(admin, corrected, remove_file=True, reason="File no longer current.")
    assert removed.evidence_id is None
    services.withdraw_credential(
        actor=admin, credential=removed, expected_revision=removed.revision, reason="Superseded."
    )
    for pk, item in ((first, upload), (second, replacement)):
        response = _download(tech, credential, pk)
        assert response.content == item.data
        assert response["Content-Type"] == "text/plain"
        assert response["Cache-Control"] == "private, no-store"
        assert response["Content-Disposition"] == (
            f'attachment; filename="credential-{credential.pk}-file-{pk}.txt"'
        )
        assert (
            AuditEvent.objects.filter(
                object_type="training.credentialfile",
                object_id=str(pk),
                actor=tech,
                action=DOWNLOAD,
            ).count()
            == 1
        )
    report = history.read_history(tech, CREDENTIAL, credential.pk)
    assert not report.incomplete
    assert [r.actor for r in report.entries] == [
        admin.username,
        lead.username,
        admin.username,
        admin.username,
    ]
    assert report.entries[1].reason == "Clearer copy."
    assert history.Change("File SHA-256", upload.sha256, replacement.sha256) in report.compare(1, 2)
    assert history.Change("File ID", str(second), None) in report.compare(2, 3)
    audit = str(list(AuditEvent.objects.values()))
    assert FIELDS["identifier"] not in audit and "Clearer copy." not in audit
    revisions = str(list(RecordRevision.objects.values()))
    for item in (upload, replacement):
        assert item.name not in audit + revisions
        assert item.data.decode() not in audit + revisions


def test_same_evidence_does_not_create_another_file_or_replace_attribution(
    lead, assigned, credential, upload
):
    copy = replace(upload, name="another.txt", sha256="0" * 64)
    edited = _correct(
        lead, credential, files=[copy], identifier="EX-712", reason="Number corrected."
    )
    assert edited.evidence_id == credential.evidence_id
    assert CredentialFile.objects.get().uploaded_by_id == credential.created_by_id


def test_scans_follow_credential_evidence_through_withdrawal(
    client, admin, tech, upload, settings, monkeypatch
):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    credential = services.add_credential(actor=admin, person=tech, files=[upload], **FIELDS)
    args = [tech.pk, credential.pk]
    detail = reverse("training:personnel:detail", args=args)
    first = reverse("training:personnel:file", args=[*args, credential.evidence_id])
    client.force_login(admin)
    for page in (detail, reverse("training:personnel:edit", args=args)):
        text = client.get(page).content.decode()
        assert "Awaiting scan" in text and first not in text
    assert client.get(first).status_code == 403
    corrected = _correct(
        admin, credential, files=[inspect_bytes("new.txt", b"New copy")], reason="Reissued."
    )
    current = reverse("training:personnel:file", args=[*args, corrected.evidence_id])
    services.withdraw_credential(
        actor=admin, credential=corrected, expected_revision=corrected.revision, reason="Replaced."
    )
    assert ScanRequest.objects.filter(source="training.credentialfile").count() == 2
    monkeypatch.setattr("attachments.clamd.scan", lambda data: data == upload.data)
    scan_job.run(timezone.now())
    client.force_login(tech)
    text = client.get(detail).content.decode()
    assert "The scanner detected a threat." in text and current not in text
    assert "Scanned (clean)" in text and first in text
    assert client.get(current).status_code == 403
    assert not AuditEvent.objects.filter(action=DOWNLOAD).exists()
    assert client.get(first).content == upload.data


def test_refused_changes_do_not_displace_evidence(admin, credential, upload):
    with pytest.raises(ValidationError):
        _correct(admin, credential, files=[upload], remove_file=True, reason="Ambiguous choice.")
    with patch(
        "training.personnel.services.record_event", side_effect=RuntimeError("audit failed")
    ):
        with pytest.raises(RuntimeError, match="audit failed"):
            _correct(
                admin, credential, files=[inspect_bytes("new.txt", b"New file")], reason="New copy."
            )
    assert CredentialFile.objects.get().pk == credential.evidence_id
    assert Credential.objects.get().revision == 1
    assert RecordRevision.objects.get(family=CREDENTIAL).number == 1


def test_file_belongs_to_the_person_and_credential_and_requires_audit(
    admin, tech, lead, credential
):
    other = services.add_credential(actor=admin, person=tech, **FIELDS)
    with pytest.raises(Http404):
        _download(admin, other, credential.evidence_id)
    with pytest.raises(Http404):
        evidence.download(
            actor=admin,
            person_id=lead.pk,
            credential_id=credential.pk,
            file_id=credential.evidence_id,
        )
    with patch(
        "training.personnel.evidence.record_event", side_effect=RuntimeError("audit failed")
    ):
        with pytest.raises(RuntimeError, match="audit failed"):
            _download(tech, credential, credential.evidence_id)
    with patch("attachments.scanning.sha256") as digest:
        digest.return_value.hexdigest.return_value = "0" * 64
        with pytest.raises(Http404):
            _download(tech, credential, credential.evidence_id)
    assert not AuditEvent.objects.filter(action=DOWNLOAD).exists()


def test_recheck_current_assignment_for_prior_files_history_and_exports(
    client, admin, tech, lead, assigned, credential, portal, module_on
):
    first = credential.evidence_id
    _correct(lead, credential, remove_file=True, reason="An earlier copy.")
    assert _download(lead, credential, first).status_code == 200
    roots = [(CREDENTIAL, credential.pk), (PERSONNEL, assigned.pk)]
    for family, pk in roots:
        assert history.read_history(lead, family, pk).entries
    services.set_supervisor(
        actor=admin,
        person=tech,
        supervisor=None,
        expected_revision=assigned.revision,
        reason="Left.",
    )
    for actor in (portal, lead):
        with pytest.raises(PermissionDenied):
            _download(actor, credential, first)
        client.force_login(actor)
        for family, pk in roots:
            for action in ("detail", "csv", "print"):
                url = reverse(f"record_history:{action}", args=[family, pk])
                response = client.get(url) if action == "detail" else client.post(url)
                assert response.status_code == 404
                assert b"An earlier copy." not in response.content
    assert not AuditEvent.objects.filter(action="record_history.exported").exists()
    module_on.is_enabled = False
    module_on.save()
    with pytest.raises(Http404):
        _download(admin, credential, first)
    client.force_login(admin)
    for family, pk in roots:
        assert client.get(reverse("record_history:detail", args=[family, pk])).status_code == 404


@pytest.mark.django_db(transaction=True)
def test_position_comparisons_and_exports_require_both_document_and_personnel_access(
    client, assigned, version, lead, tech, admin
):
    reason = "Revised dispatch duties."
    services.set_position(
        actor=lead, person=tech, version=version, expected_revision=assigned.revision, reason=reason
    )
    client.force_login(tech)
    detail = reverse("record_history:detail", args=[PERSONNEL, assigned.pk])
    page = client.get(detail, {"earlier": 1, "later": 2})
    assert page.status_code == 200
    assert b"DOC-101" in page.content
    assert reason.encode() in page.content
    assert page.context["comparison"]
    assert b"position_version_id" not in page.content
    retire(lead, version.document, laboratory_today(), days=0)
    authorized = history.read_history(lead, PERSONNEL, assigned.pk)
    assert reason in repr(authorized) and "DOC-101" in repr(authorized.compare(1, 2))
    # A removal also has to check the document the record used to point at.
    services.set_position(
        actor=lead, person=tech, version=None, expected_revision=2, reason="Removed DOC-101."
    )
    hidden = history.read_history(tech, PERSONNEL, assigned.pk)
    assert reason not in repr(hidden) and "DOC-101" not in repr(hidden)
    assert [entry.number for entry in hidden.entries] == [1]
    with pytest.raises(Http404):
        hidden.compare(1, 2)

    LabModule.objects.filter(key="documents").update(is_enabled=False)
    client.force_login(admin)
    for action in ("detail", "csv", "print"):
        url = reverse(f"record_history:{action}", args=[PERSONNEL, assigned.pk])
        response = client.get(url) if action == "detail" else client.post(url)
        assert response.status_code == 200
        body = b"".join(response.streaming_content) if response.streaming else response.content
        assert b"Team transfer." in body
        assert reason.encode() not in body
        assert b"DOC-101" not in body
        assert b"Position changed" not in body
        assert b"position_version_id" not in body
    assert RecordRevision.objects.filter(family=PERSONNEL).count() == 3


def test_no_substitution_of_a_different_person_in_history(admin, tech, lead, assigned, credential):
    other = services.add_credential(actor=admin, person=admin, **FIELDS)
    for actor in (tech, lead):
        with pytest.raises(Http404):
            history.read_history(actor, CREDENTIAL, other.pk)
    lead.groups.clear()
    with pytest.raises(PermissionDenied):
        _download(lead, credential, credential.evidence_id)
    with pytest.raises(Http404):
        history.read_history(lead, PERSONNEL, assigned.pk)
    with pytest.raises(Http404):
        history.read_history(lead, CREDENTIAL, credential.pk)
