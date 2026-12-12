"""The portal publishes a signed version, never the staff document or its history."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from attachments import scan_job
from attachments.inspection import inspect_bytes
from attachments.models import ScanRequest
from documents import client_instructions, reading, services
from documents.models import DocumentType
from documents.sample import text_pdf

from .conftest import grant, signed_submission
from .test_flow import approved
from .test_pages import effective, fresh, submitted, upload
from .test_reading_requests import assign
from .test_reviews import approve, review, schedule

pytestmark = pytest.mark.django_db


def instruction(lead, team, number="HELP-01", title="Getting help from the desk"):
    return services.create_document(
        actor=lead,
        owner_team=team,
        doc_type=DocumentType.CLIENT_INSTRUCTION,
        number=number,
        title=title,
    )


def help_file(line="Choose New ticket to contact the desk."):
    return inspect_bytes("private-original.pdf", text_pdf([line]))


@pytest.fixture
def approver(make_user):
    return grant(make_user("reviewer", "technical"), "approve_client_instructions")


@pytest.fixture
def published(module_on, lead, team, approver):
    return effective(lead, approver, instruction(lead, team), help_file())


def download(document):
    return reverse("portal:instruction-file", args=[document.pk])


def test_signed_copy_only_and_link_tracks_effective_day(
    client, portal, published, lead, approver, team, rf, django_assert_num_queries
):
    today = services.laboratory_today()
    tomorrow = today + timedelta(days=1)
    document = published.document
    url = download(document)
    library = reverse("portal:instructions")
    client.force_login(portal)
    assert library in client.get(reverse("portal:home")).content.decode()
    services.edit_document(
        actor=lead,
        document=document,
        title="Updated ticket guide",
        owner_team=team,
        reason="Prepare the new title.",
        expected_revision=document.revision,
    )
    replacement = help_file("Open Tickets to check your replies.")
    effective(lead, approver, document, replacement, label="next", day=tomorrow)
    effective(lead, approver, instruction(lead, team, "HELP-02", "Contact us"), help_file())
    request = rf.get(library)
    request.user = portal
    with django_assert_num_queries(5):
        # Switch, account, groups, organization and one query for every signed copy.
        rows = client_instructions.library(request)
    assert [row.number for row in rows] == ["HELP-01", "HELP-02"]
    by_title = client.get(library, {"sort": "title"}).context["page_obj"]
    assert [row.number for row in by_title] == ["HELP-02", "HELP-01"]
    response = client.get(library, {"q": "GETTING help"})
    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    page = response.content.decode()
    assert document.title in page and url in page and today.isoformat() in page
    assert "HELP-02" not in page
    for hidden in ("Updated ticket guide", "private-original.pdf", "First issue.", "reviewer"):
        assert hidden not in page
    assert b"No instructions match" in client.get(library, {"q": "Updated"}).content
    assert b"These filters cannot be applied" in client.get(library, {"q": "x" * 201}).content
    response = client.get(url)
    assert response.content == bytes(help_file().data)
    assert response.headers["Content-Disposition"] == 'attachment; filename="HELP-01-version-1.pdf"'
    assert response.headers["Content-Type"] == "application/pdf"
    assert "no-store" in response.headers["Cache-Control"]
    assert "sandbox" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    with services.one_day(tomorrow):
        page = client.get(library, {"q": "help-01"}).content.decode()
        assert "Updated ticket guide" in page and document.title not in page
        assert "HELP-02" not in page
        response = client.get(url, {"version": published.pk})
        assert response.content == bytes(replacement.data)
        assert "HELP-01-version-next.pdf" in response.headers["Content-Disposition"]
        services.retire_document(
            actor=lead,
            document=document,
            retired_on=tomorrow,
            reason="The guide is no longer needed.",
            expected_revision=fresh(document).revision,
        )
        assert url not in client.get(library).content.decode()
        assert client.get(url).status_code == 404
        assert client_instructions.current_instruction(portal, document.pk) is None


def test_unreleased_and_staff_only_documents_are_absent(
    client, module_on, portal, lead, team, approver, director
):
    client.force_login(portal)
    library = reverse("portal:instructions")
    file = help_file()
    for number, prepare in (("DRAFT", upload), ("REVIEW", submitted)):
        document = instruction(lead, team, number)
        prepare(lead, document, file)
        assert client.get(download(document)).status_code == 404
    document = instruction(lead, team, "APPROVED")
    version = approved(lead, approver, document, file)
    assert client.get(download(document)).status_code == 404
    services.withdraw_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        reason="Use another guide.",
        expected_revision=fresh(document).revision,
    )
    assert client.get(download(document)).status_code == 404
    future = instruction(lead, team, "FUTURE")
    effective(lead, approver, future, file, day=services.laboratory_today() + timedelta(days=1))
    assert client.get(download(future)).status_code == 404
    internal = services.create_document(
        actor=lead,
        owner_team=team,
        number="STAFF",
        title="Staff help",
        doc_type=DocumentType.PROCEDURE,
    )
    effective(lead, director, internal, file)
    assert client.get(download(internal)).status_code == 404
    page = client.get(library).content.decode()
    assert "No instructions available" in page
    assert document.title not in page and internal.title not in page


def test_portal_reader_and_module_checked_on_every_read(
    client, portal, published, admin, module_on
):
    library = reverse("portal:instructions")
    file = download(published.document)
    urls = (library, file)
    for url in urls:
        assert client.get(url).status_code == 302
    client.force_login(admin)
    for url in urls:
        assert client.get(url).status_code == 403
    assert client_instructions.current_instruction(admin, published.document_id) is None
    assert client_instructions.preview_instruction(admin, published.document_id).number == "HELP-01"
    assert client_instructions.preview_instruction(portal, published.document_id) is None
    client.force_login(portal)
    for url in urls:
        assert client.post(url).status_code == 405
    assert (
        client.get(
            reverse("documents:version-file", args=[published.document_id, published.pk])
        ).status_code
        == 403
    )
    assert (
        client_instructions.current_instruction(portal, published.document_id).number == "HELP-01"
    )
    organization = fresh(portal.client)
    organization.is_active = False
    organization.save(update_fields=["is_active"])
    assert client_instructions.current_instruction(portal, published.document_id) is None
    assert library not in client.get(reverse("portal:home")).content.decode()
    for url in urls:
        assert client.get(url).status_code == 403
    organization.is_active = True
    organization.save(update_fields=["is_active"])
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    assert client_instructions.current_instruction(portal, published.document_id) is None
    assert client_instructions.preview_instruction(admin, published.document_id) is None
    assert library not in client.get(reverse("portal:home")).content.decode()
    for url in urls:
        assert client.get(url).status_code == 404
        assert Client(enforce_csrf_checks=True).post(url).status_code == 404
        assert client.get(url.rstrip("/")).status_code == 404


def test_a_deactivated_reader_cannot_reuse_a_cached_account(rf, portal, published):
    request = rf.get(download(published.document))
    request.user = portal
    current = fresh(portal)
    current.is_active = False
    current.save(update_fields=["is_active"])
    assert portal.is_active
    assert client_instructions.current_instruction(portal, published.document_id) is None
    with pytest.raises(PermissionDenied):
        client_instructions.current_file(request, published.document_id)
    request.user = portal
    with pytest.raises(PermissionDenied):
        client_instructions.library(request)


@pytest.mark.parametrize("damaged", ("approval", "file"))
def test_damaged_approval_or_file_suppresses_the_whole_entry(
    client, portal, admin, published, damaged
):
    # Simulate storage damage. The normal database guards reject both changes.
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        if damaged == "approval":
            cursor.execute("ALTER TABLE core_signoff DISABLE TRIGGER USER")
            try:
                cursor.execute(
                    "UPDATE core_signoff SET signer_name = 'Another person' WHERE id = %s",
                    [published.approval_id],
                )
            finally:
                cursor.execute("ALTER TABLE core_signoff ENABLE TRIGGER USER")
        else:
            cursor.execute("ALTER TABLE documents_versionfile DISABLE TRIGGER USER")
            try:
                cursor.execute(
                    "UPDATE documents_versionfile SET data = set_byte(data, 0, 0) "
                    "WHERE version_id = %s",
                    [published.pk],
                )
            finally:
                cursor.execute("ALTER TABLE documents_versionfile ENABLE TRIGGER USER")
    client.force_login(portal)
    assert b"No instructions available" in client.get(reverse("portal:instructions")).content
    assert client.get(download(published.document)).status_code == 404
    assert client_instructions.current_instruction(portal, published.document_id) is None
    assert client_instructions.preview_instruction(admin, published.document_id) is None


def test_held_version_waits_for_scan_before_approval_and_download(
    client, module_on, lead, approver, team, portal, settings, monkeypatch
):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    document = instruction(lead, team)
    file = inspect_bytes("guide.txt", b"Contact the desk.")
    version = submitted(lead, document, file)
    assert ScanRequest.objects.filter(source="documents.version", object_id=version.pk).exists()
    detail = reverse("documents:detail", args=[document.pk])
    staff_file = reverse("documents:version-file", args=[document.pk, version.pk])
    client.force_login(approver)
    page = client.get(detail).content.decode()
    assert "Awaiting scan" in page and staff_file not in page
    assert reverse("documents:version-approve", args=[document.pk, version.pk]) not in page
    assert reverse("documents:version-return", args=[document.pk, version.pk]) in page
    assert client.get(staff_file).status_code == 403
    with pytest.raises(ValidationError, match="Awaiting scan"):
        approve(approver, document, version)
    assert not fresh(version).approval_id
    client.force_login(portal)
    assert client.get(download(document)).status_code == 404

    monkeypatch.setattr("attachments.clamd.scan", lambda data: True)
    scan_job.run(timezone.now())
    approve(approver, document, version)
    schedule(lead, document, version, services.laboratory_today())
    assert client.get(download(document)).content == file.data
    client.force_login(approver)
    assert client.get(staff_file).content == file.data


def test_existing_instruction_held_on_enablement_preserves_signed_facts(
    client, module_on, lead, approver, team, portal, tech, settings, monkeypatch
):
    document = instruction(lead, team)
    version = effective(lead, approver, document, inspect_bytes("guide.txt", b"Desk hours"))
    assign(lead, document, person=tech)
    checksum = version.approval.checksum
    library = reverse("portal:instructions")
    client.force_login(portal)
    assert b"Not scanned" in client.get(library).content
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    assert client.get(download(document)).status_code == 403
    assert b"Awaiting scan" in client.get(library).content

    monkeypatch.setattr("attachments.clamd.scan", lambda data: False)
    scan_job.run(timezone.now())
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    page = client.get(library).content.decode()
    assert "Quarantined" in page and "The scanner detected a threat." in page
    assert document.title in page and download(document) not in page
    assert client.get(download(document)).status_code == 403
    client.force_login(lead)
    assert (
        client.get(reverse("documents:version-file", args=[document.pk, version.pk])).status_code
        == 403
    )
    with pytest.raises(ValidationError, match="threat"):
        review(approver, document, version)
    client.force_login(tech)
    waiting = client.get(reverse("documents:to-read")).content
    assert b"Quarantined" in waiting
    assert reverse("documents:acknowledge", args=[document.pk, version.pk]).encode() not in waiting
    with pytest.raises(ValidationError, match="threat"):
        reading.acknowledge(actor=tech, document=document, version_id=version.pk)
    current = fresh(version)
    assert current.approval.checksum == checksum
    assert services.decision_intact(current, current.approval)


def test_held_approved_version_can_be_withdrawn_but_not_scheduled(
    module_on, lead, approver, team, settings
):
    document = instruction(lead, team)
    version = approved(lead, approver, document, inspect_bytes("guide.txt", b"Office hours"))
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    with pytest.raises(ValidationError, match="Awaiting scan"):
        schedule(lead, document, version, services.laboratory_today())
    services.withdraw_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        reason="Replace the guide.",
        expected_revision=fresh(document).revision,
    )
    assert fresh(version).state == "withdrawn"


def test_approval_opened_before_hold_cannot_be_signed_but_can_be_returned(
    client, module_on, lead, approver, team, settings
):
    document = instruction(lead, team)
    version = submitted(lead, document, inspect_bytes("guide.txt", b"Contact the desk"))
    keys = [document.pk, version.pk]
    client.force_login(approver)
    approval = reverse("documents:version-approve", args=keys)
    shown = signed_submission(client.get(approval), reason="Checked the guide.")
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    refused = client.post(approval, shown)
    assert refused.status_code == 200 and refused.context["unavailable"] == "Awaiting scan"
    assert reverse("documents:version-file", args=keys).encode() not in refused.content
    assert not fresh(version).approval_id
    reject = reverse("documents:version-return", args=keys)
    response = client.post(
        reject, signed_submission(client.get(reject), reason="Replace the guide.")
    )
    assert response.status_code == 302 and fresh(version).rejection_id
