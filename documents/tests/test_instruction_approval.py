"""Staff publishing a synthetic desk guide through controlled documents."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from attachments.inspection import inspect_bytes
from core import signoffs
from core.models import AuditEvent
from documents import services
from documents.models import Document, DocumentType
from documents.sample import text_pdf

from .conftest import grant, signed_submission
from .test_master_list import listed, rows_of
from .test_reviews import fresh, review, submit, upload

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

KIND = DocumentType.CLIENT_INSTRUCTION
GRANT = "approve_client_instructions"
AUDIENCE = b"signed-in users from every active client organization"


@pytest.fixture
def instruction(client, lead, team):
    client.force_login(lead)
    url = reverse("documents:create")
    assert AUDIENCE in client.get(url).content
    response = client.post(
        url,
        {
            "number": "DESK-1",
            "title": "Contact the desk",
            "doc_type": KIND,
            "owner_team": team.pk,
        },
    )
    assert response.status_code == 302
    return Document.objects.get(number="DESK-1", doc_type=KIND)


@pytest.fixture
def pending(instruction, lead):
    file = inspect_bytes("help.pdf", text_pdf(["Ask the desk for help."]))
    version = upload(lead, instruction, file)
    submit(lead, instruction, version)
    return fresh(version)


def test_sign_schedule_and_review(client, pending, lead, agent, tech):
    document = pending.document
    group = Group.objects.create(name="Desk editors")
    group.permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=GRANT)
    )
    agent.groups.add(group)
    client.force_login(agent)
    args = [document.pk, pending.pk]
    url = reverse("documents:version-approve", args=args)
    page = client.get(url)
    assert AUDIENCE in page.content and b"Instruction for clients" in page.content
    signed = client.post(url, signed_submission(page, reason="Checked the desk contact options."))
    assert signed.status_code == 302
    version = fresh(pending)
    assert services.decision_intact(version, version.approval)
    assert signoffs.signed(version.approval)["record"]["document"]["type"] == KIND
    assert AuditEvent.objects.get(action="document.version_approved").actor == agent

    client.force_login(lead)
    edit = reverse("documents:edit", args=[document.pk])
    assert b"Clients see the title signed at approval" in client.get(edit).content
    changed, _ = services.edit_document(
        actor=lead,
        document=document,
        expected_revision=fresh(document).revision,
        title="New desk hours",
        owner_team=document.owner_team,
        reason="Prepare the next edition.",
    )
    schedule = reverse("documents:version-schedule", args=args)
    page = client.get(schedule)
    assert AUDIENCE in page.content and b"DESK-1 Contact the desk" in page.content
    response = client.post(
        schedule,
        {
            "effective_from": services.laboratory_today().isoformat(),
            "expected_revision": changed.revision,
            "reason": "Make the signed edition available.",
        },
    )
    assert response.status_code == 302
    assert AUDIENCE in client.get(reverse("documents:version-add", args=[document.pk])).content
    assert review(agent, changed, version).sign_off.signed_by == agent
    client.force_login(tech)
    assert listed(client, doc_type=KIND) == ["DESK-1"]
    (row,) = rows_of(client.get(reverse("documents:master-list"), {"doc_type": KIND}))
    assert row["Type"] == "Instruction for clients" and row["Version in effect"] == version.label


def test_approval_requires_a_live_specific_grant_and_a_staff_role(
    pending, lead, director, make_user, no_role, tech
):
    superuser = make_user("owner", "admin", is_staff=True, is_superuser=True)
    ended = grant(tech, GRANT)
    CapabilityEnd.objects.create(
        user=ended,
        permission=ended.user_permissions.get(codename=GRANT),
        ends_at=timezone.now() - timedelta(days=1),
    )
    for actor in (lead, director, superuser, grant(no_role, GRANT), ended):
        assert not services.may_approve(actor, KIND)
        with pytest.raises(PermissionDenied):
            services.approve_version(
                actor=actor,
                document=pending.document,
                version_id=pending.pk,
                expected_revision=pending.document.revision,
                reason="Checked the contact options.",
            )
    assert fresh(pending).approval_id is None


def test_existing_documents_cannot_be_repurposed(instruction, lead, team):
    internal = services.create_document(
        actor=lead, number="DESK-2", title="Staff desk hours", doc_type="form", owner_team=team
    )
    for document, kind in ((internal, KIND), (instruction, "form")):
        with pytest.raises(DatabaseError, match="type cannot be changed"), transaction.atomic():
            Document.objects.filter(pk=document.pk).update(doc_type=kind)


@pytest.mark.django_db(transaction=True)
def test_rollback_preserves_instructions(instruction):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="Client instructions exist"):
            MigrationExecutor(connection).migrate([("documents", "0007_document_laboratory")])
        assert fresh(instruction).doc_type == KIND
    finally:
        MigrationExecutor(connection).migrate(leaves)
