"""Ticket forms reference document identities. Publication still belongs to controlled documents."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.urls import reverse

from attachments.inspection import inspect_bytes
from core.models import AuditEvent, LabModule
from documents import services as documents
from documents.models import DocumentType
from documents.sample import text_pdf
from request_forms import definition, services
from request_forms.models import RequestTemplate

pytestmark = pytest.mark.django_db
TITLE = "Getting help from the desk"


@pytest.fixture
def documents_enabled(db):
    return LabModule.objects.create(key="documents", is_enabled=True, revision=1)


@pytest.fixture
def instruction(documents_enabled, admin, logistics):
    return documents.create_document(
        actor=admin,
        number="DESK-HELP",
        title=TITLE,
        doc_type=DocumentType.CLIENT_INSTRUCTION,
        owner_team=logistics,
    )


def setup_url(action, template=None):
    return reverse(f"request_forms:template-{action}", args=[template.pk] if template else [])


def edit_data(template, **values):
    return {
        "name": template.name,
        "category": template.category_id,
        "icon": template.icon,
        "offered_in_portal": "on",
        "is_active": "on",
        "expected_revision": template.revision,
        "reason": "Update desk guidance.",
        **values,
    }


def retire(document, admin):
    document.refresh_from_db()
    return documents.retire_document(
        actor=admin,
        document=document,
        retired_on=documents.laboratory_today(),
        reason="Replaced the guide.",
        expected_revision=document.revision,
    )


def test_admin_sets_copies_and_clears_an_instruction(client, admin, pickup_category, instruction):
    client.force_login(admin)
    response = client.post(
        setup_url("create"),
        {
            "name": "Ask the desk",
            "category": pickup_category.pk,
            "icon": "clock-history",
            "offered_in_portal": "on",
            "instruction": instruction.pk,
        },
    )
    template = RequestTemplate.objects.get(key="ask-the-desk")
    assert response.url == setup_url("detail", template)
    assert template.instruction_id == instruction.pk
    event = AuditEvent.objects.get(action="request_form.created", object_id=str(template.pk))
    assert event.after["instruction"] == instruction.pk
    page = client.get(response.url)
    assert reverse("documents:detail", args=[instruction.pk]).encode() in page.content
    assert b"No version is available in the portal." in page.content

    copy_url = setup_url("copy", template)
    assert client.get(copy_url).context["form"]["instruction"].value() == instruction.pk
    response = client.post(copy_url, {"name": "Ask the desk again", "instruction": instruction.pk})
    copy = RequestTemplate.objects.get(key="ask-the-desk-again")
    assert response.url == setup_url("detail", copy) and copy.instruction_id == instruction.pk

    token = definition.token(template)
    response = client.post(setup_url("edit", template), edit_data(template, instruction=""))
    assert response.url == setup_url("detail", template)
    template.refresh_from_db()
    assert template.instruction_id is None and not definition.unchanged(template, token)
    event = AuditEvent.objects.get(action="request_form.updated", object_id=str(template.pk))
    assert (event.before["instruction"], event.after["instruction"], event.reason) == (
        instruction.pk,
        None,
        "Update desk guidance.",
    )


def test_lookup_and_service_reject_wrong_type_and_retired_instructions(
    client, admin, agent, portal_user, logistics, pickup, instruction
):
    internal = documents.create_document(
        actor=admin,
        number="DESK-STAFF",
        title="Desk staff notes",
        doc_type=DocumentType.POLICY,
        owner_team=logistics,
    )
    obsolete = documents.create_document(
        actor=admin,
        number="DESK-OLD",
        title="Retired desk guide",
        doc_type=DocumentType.CLIENT_INSTRUCTION,
        owner_team=logistics,
    )
    lookup = reverse("lookup", args=["ticket-form-instructions"])
    for account in (agent, portal_user):
        client.force_login(account)
        assert client.get(lookup).status_code == 403
    client.force_login(admin)
    assert client.get(lookup, {"q": TITLE}).json()["results"] == [
        {"value": str(instruction.pk), "text": f"{instruction.number} · {TITLE}"},
    ]
    # This value passed form validation when drawn but was retired before setup used it.
    assert client.get(lookup, {"q": obsolete.number}).json()["results"]
    retire(obsolete, admin)
    assert client.get(lookup, {"q": obsolete.number}).json()["results"] == []
    assert client.get(lookup, {"q": internal.number}).json()["results"] == []
    for blocked in (internal, obsolete):
        with pytest.raises(ValidationError) as caught:
            services.update_template(
                actor=admin,
                template_id=pickup.pk,
                expected_revision=pickup.revision,
                reason="Select a guide.",
                instruction=blocked,
            )
        assert "instruction" in caught.value.message_dict
        response = client.post(setup_url("edit", pickup), edit_data(pickup, instruction=blocked.pk))
        assert "instruction" in response.context["form"].errors
    pickup.refresh_from_db()
    assert pickup.instruction_id is None


def test_dormant_instruction_kept_on_edit_and_not_inherited_by_copy(
    client, admin, pickup, instruction, documents_enabled
):
    pickup = services.update_template(
        actor=admin,
        template_id=pickup.pk,
        expected_revision=pickup.revision,
        reason="Add a guide.",
        instruction=instruction,
    )
    documents_enabled.is_enabled = False
    documents_enabled.save(update_fields=["is_enabled"])
    client.force_login(admin)
    edit = setup_url("edit", pickup)
    copy = setup_url("copy", pickup)
    assert "instruction" not in client.get(edit).context["form"].fields
    assert "instruction" not in client.get(copy).context["form"].fields
    response = client.post(edit, edit_data(pickup, name="Arrange pickup"))
    assert response.url == setup_url("detail", pickup)
    pickup.refresh_from_db()
    assert pickup.instruction_id == instruction.pk
    assert client.post(copy, {"name": "Dormant copy"}).status_code == 302
    assert RequestTemplate.objects.get(key="dormant-copy").instruction_id is None

    documents_enabled.is_enabled = True
    documents_enabled.save(update_fields=["is_enabled"])
    assert client.post(copy, {"name": "Copy drawn while off"}).status_code == 302
    assert RequestTemplate.objects.get(key="copy-drawn-while-off").instruction_id is None
    retire(instruction, admin)
    assert client.get(edit).context["form"]["instruction"].value() == instruction.pk
    assert client.get(copy).context["form"]["instruction"].value() is None
    response = client.post(
        edit, edit_data(pickup, name="Arrange a visit", instruction=instruction.pk)
    )
    assert response.url == setup_url("detail", pickup)
    pickup.refresh_from_db()
    assert pickup.instruction_id == instruction.pk


def test_portal_form_uses_signed_effective_instruction_and_preserves_form_scope(
    client, admin, make_user, pickup, instruction, portal_user, outsider, clinic, documents_enabled
):
    signer = make_user("help_reviewer", "technical")
    signer.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts",
            codename="approve_client_instructions",
        )
    )
    pickup = services.update_template(
        actor=admin,
        template_id=pickup.pk,
        expected_revision=pickup.revision,
        reason="Add a guide.",
        instruction=instruction,
        clients=[clinic],
    )
    url = reverse("portal_forms:raise", args=[pickup.key])
    download = reverse("portal:instruction-file", args=[instruction.pk])
    library = reverse("portal:instructions")
    client.force_login(outsider)
    assert client.get(url).status_code == 404
    client.force_login(portal_user)
    page = client.get(url)
    assert page.status_code == 200
    assert TITLE.encode() not in page.content and download.encode() not in page.content

    today = documents.laboratory_today()
    tomorrow = today + timedelta(days=1)
    version = documents.add_version(
        actor=admin,
        document=instruction,
        label="1",
        change_summary="First issue.",
        upload=inspect_bytes(
            "desk-guide.pdf", text_pdf(["Choose New ticket to contact the desk."])
        ),
        expected_revision=instruction.revision,
    )
    instruction.refresh_from_db()
    documents.submit_version(
        actor=admin,
        document=instruction,
        version_id=version.pk,
        reason="Ready to review.",
        expected_revision=instruction.revision,
    )
    instruction.refresh_from_db()
    documents.approve_version(
        actor=signer,
        document=instruction,
        version_id=version.pk,
        reason="Checked the desk guide.",
        expected_revision=instruction.revision,
    )
    instruction.refresh_from_db()
    documents.schedule_version(
        actor=admin,
        document=instruction,
        version_id=version.pk,
        effective_from=tomorrow,
        expected_revision=instruction.revision,
        reason="Make it available tomorrow.",
    )
    assert TITLE.encode() not in client.get(url).content

    with documents.one_day(tomorrow):
        page = client.get(url)
        assert TITLE.encode() in page.content and download.encode() in page.content
        assert f'href="{library}">Browse instructions'.encode() in page.content
        assert b"desk-guide.pdf" not in page.content
        with override_settings(ATTACHMENT_SCANNER_SOCKET="/tmp/example-scanner.sock"):
            held = client.get(url)
            assert b"Awaiting scan" in held.content and download.encode() not in held.content
            assert TITLE.encode() in held.content
        client.force_login(admin)
        preview = client.get(setup_url("preview", pickup))
        assert TITLE.encode() in preview.content and download.encode() not in preview.content
        client.force_login(portal_user)

        documents_enabled.is_enabled = False
        documents_enabled.save(update_fields=["is_enabled"])
        page = client.get(url)
        assert page.status_code == 200 and TITLE.encode() not in page.content
        assert download.encode() not in page.content
        documents_enabled.is_enabled = True
        documents_enabled.save(update_fields=["is_enabled"])
        retire(instruction, admin)
        page = client.get(url)
        assert page.status_code == 200 and TITLE.encode() not in page.content
        assert download.encode() not in page.content
        pickup.refresh_from_db()
        assert pickup.instruction_id == instruction.pk
