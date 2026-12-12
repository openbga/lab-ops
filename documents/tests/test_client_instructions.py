"""The portal publishes a signed version, never the staff document or its history."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import Client
from django.urls import reverse

from attachments.inspection import inspect_bytes
from documents import client_instructions, services
from documents.models import DocumentType
from documents.sample import text_pdf

from .conftest import grant
from .test_flow import approved
from .test_pages import effective, fresh, submitted, upload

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
