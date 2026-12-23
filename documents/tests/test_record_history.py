import pytest
from django.core.exceptions import ValidationError
from django.http import Http404
from django.urls import reverse

from core import history
from core.audit import record_event
from core.models import AuditEvent, RecordRevision, SignOff
from documents import reading, services
from documents.models import Document, ReadingRequest
from locations.timezones import display_time

from .conftest import signed_submission
from .test_flow import approved, fresh, new_document, upload

pytestmark = pytest.mark.django_db


def test_document_history_keeps_fields_and_signatures(module_on, lead, director, team, pdf):
    document = new_document(lead, team)
    version = approved(lead, director, document, pdf)
    sealed = fresh(version).approval
    expected = fresh(document).revision
    team.name = "Clinical Chemistry"
    team.save(update_fields=["name"])
    services.edit_document(
        actor=lead,
        document=document,
        title="Serum glucose assay",
        owner_team=team,
        expected_revision=expected,
        reason="Clarify the specimen type.",
    )
    record = history.read_history(director, "document", document.pk, kinds=("document_approval",))
    assert not record.incomplete
    assert [(e.action, e.reason) for e in record.since] == [
        ("Edited", "Clarify the specimen type.")
    ]
    assert record.signed_boundary.id == sealed.pk
    assert record.signatures[0].intact
    assert fresh(sealed).checksum == sealed.checksum
    values = {change.field: (change.before, change.after) for change in record.compare(1, 5)}
    assert values["Title"] == ("Glucose assay", "Serum glucose assay")
    fixed_team = f"Chemistry (Team #{team.pk})"
    assert values["Owner team"] == (fixed_team, fixed_team)
    assert values[f"Version 1 (#{version.pk}) · File checksum (SHA-256)"] == (None, pdf.sha256)
    assert pdf.name not in str(values)
    assert AuditEvent.objects.get(action="document.edited").reason == "Clarify the specimen type."


def test_missing_change_reason_preserves_version_and_revisions(module_on, lead, team, pdf):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    expected = fresh(document).revision
    with pytest.raises(ValidationError) as refused:
        services.submit_version(
            actor=lead, document=document, version_id=version.pk, expected_revision=expected
        )
    assert "reason" in refused.value.error_dict
    assert fresh(version).state == "draft"
    assert fresh(document).revision == expected
    assert RecordRevision.objects.filter(family="document", record_id=document.pk).count() == 2
    assert not AuditEvent.objects.filter(action="document.version_submitted").exists()


def test_a_transition_without_its_audit_event_is_rolled_back(
    module_on, lead, team, pdf, monkeypatch
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    expected = fresh(document).revision
    monkeypatch.setattr(services, "record_event", lambda **event: None)
    with pytest.raises(RuntimeError, match="No change event"):
        services.submit_version(
            actor=lead,
            document=document,
            version_id=version.pk,
            expected_revision=expected,
            reason="The draft is ready to review.",
        )
    assert fresh(version).state == "draft"
    assert fresh(document).revision == expected
    assert RecordRevision.objects.filter(family="document", record_id=document.pk).count() == 2


def test_legacy_document_history_uses_only_recorded_safe_fields(module_on, lead, team):
    document = Document.objects.create(
        created_by=lead, number="LEGACY-1", title="Legacy", doc_type="procedure", owner_team=team
    )
    record_event(
        actor=lead,
        action="document.created",
        obj=document,
        after={"title": "Legacy", "file_name": "synthetic-hidden.pdf"},
    )
    services.edit_document(
        actor=lead,
        document=document,
        title="Renamed",
        owner_team=team,
        expected_revision=1,
        reason="Align the title with the procedure.",
    )
    record = history.read_history(lead, "document", document.pk)
    legacy, latest = record.entries
    assert record.incomplete and legacy.partial and legacy.number is None
    assert [(c.field, c.after) for c in legacy.changes] == [("Title", "Legacy")]
    assert [(c.field, c.before, c.after) for c in latest.changes] == [
        ("Title", "Legacy", "Renamed")
    ]


def test_reading_request_history_is_private_and_independent(
    module_on, lead, director, tech, agent, team, pdf
):
    document = new_document(lead, team)
    version = approved(lead, director, document, pdf)
    reading.assign(
        actor=lead,
        document=document,
        expected_revision=fresh(document).revision,
        person=tech,
        reason="Manager-only context for this assignment.",
    )
    services.schedule_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        effective_from=services.laboratory_today(),
        expected_revision=fresh(document).revision,
        reason="Manager-only context for scheduling.",
    )
    request = ReadingRequest.objects.get(version=version, person=tech)
    waiting = history.read_history(tech, "document-reading", request.pk)
    assert not waiting.incomplete
    assert waiting.entries[0].reason == reading.READING_DELIVERY_REASON
    assert "Manager-only context" not in str(waiting)
    with pytest.raises(Http404):
        history.read_history(agent, "document-reading", request.pk)
    with pytest.raises(Http404):
        history.read_history(tech, "document", document.pk)
    count = len(history.read_history(lead, "document", document.pk).entries)
    reading.acknowledge(
        actor=tech,
        document=document,
        version_id=version.pk,
        reason="Read before starting this procedure.",
    )
    record = history.read_history(tech, "document-reading", request.pk)
    assert not record.incomplete and len(record.revisions) == 2
    assert record.entries[-1].reason == "Read before starting this procedure."
    assert record.signatures[0].intact
    assert record.signed_boundary.id == fresh(request).sign_off_id
    parent = history.read_history(lead, "document", document.pk)
    assert len(parent.entries) == count
    assert record.signatures[0] in parent.signatures


def test_signer_reads_history_again_when_reading_changed_after_preview(
    client, module_on, lead, director, tech, team, pdf
):
    document = new_document(lead, team)
    current = approved(lead, director, document, pdf)
    reading.assign(
        actor=lead,
        document=document,
        expected_revision=fresh(document).revision,
        person=tech,
        reason="Assign the procedure to the person who uses it.",
    )
    services.schedule_version(
        actor=lead,
        document=document,
        version_id=current.pk,
        effective_from=services.laboratory_today(),
        expected_revision=fresh(document).revision,
        reason="Release the approved procedure.",
    )
    proposed = upload(lead, document, pdf, label="2")
    services.submit_version(
        actor=lead,
        document=document,
        version_id=proposed.pk,
        expected_revision=fresh(document).revision,
        reason="Prepared the new version.",
    )
    client.force_login(director)
    url = reverse("documents:version-approve", args=[document.pk, proposed.pk])
    preview = client.get(url)
    assert preview.status_code == 200
    submitted = fresh(proposed).submitted_at
    local = display_time(submitted, "", "Y-m-d H:i:s.u T")
    instant = display_time(submitted, "", "c")
    assert f'<time dir="ltr" datetime="{instant}">{local}</time>' in preview.text
    assert f">{submitted.isoformat()}<" not in preview.text
    data = signed_submission(preview, reason="Checked the proposed revision.")
    old_revision = fresh(document).revision
    reading.acknowledge(
        actor=tech, document=document, version_id=current.pk, reason="Read the current version."
    )
    assert fresh(document).revision == old_revision
    refused = client.post(url, data)
    assert refused.status_code == 200
    assert "record history changed" in refused.context["form"].errors["history_boundary"][0]
    assert not SignOff.objects.filter(
        record_type=services.SIGNED_RECORD, record_id=proposed.pk
    ).exists()
    redrawn = signed_submission(refused, reason="Checked the proposed revision.")
    assert client.post(url, redrawn).status_code == 302
