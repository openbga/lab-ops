"""The life of a controlled document through the services: added, a version uploaded, sent for
approval, approved with a sign-off, made effective, replaced by a later version that retires it,
and the document retired. Each step is audited, advances the document's revision and is refused
when the revision is stale or the account may not make it."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.http import Http404
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import selectors, services
from documents.models import Document, Version, VersionFile

from .conftest import grant


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


def new_document(actor, team, number="SOP-CHEM-012", doc_type="procedure"):
    return services.create_document(
        actor=actor, number=number, title="Glucose assay", doc_type=doc_type, owner_team=team
    )


def upload(actor, document, pdf, label="1"):
    document = fresh(document)
    return services.add_version(
        actor=actor,
        document=document,
        label=label,
        change_summary="First issue.",
        upload=pdf,
        expected_revision=document.revision,
    )


def approved(lead, director, document, pdf, label="1"):
    version = upload(lead, document, pdf, label)
    document = fresh(document)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    document = fresh(document)
    services.approve_version(
        actor=director,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="Checked the draft and its file.",
    )
    return fresh(version)


@pytest.mark.django_db
def test_a_document_from_first_version_to_retirement(module_on, lead, director, team, pdf):
    today = timezone.localdate()
    document = new_document(lead, team)
    assert document.revision == 1
    version = upload(lead, document, pdf)
    assert version.state == "draft" and version.sha256 == pdf.sha256
    assert bytes(VersionFile.objects.get(version=version).data) == bytes(pdf.data)
    assert fresh(document).revision == 2

    version = approved(lead, director, document, pdf, label="1") if False else version
    document = fresh(document)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    document = fresh(document)
    services.approve_version(
        actor=director,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="Checked the draft and its file.",
    )
    version = fresh(version)
    assert version.state == "approved" and version.status(today) == "approved"
    sign_off = version.approval
    assert sign_off.meaning == "approved" and sign_off.signed_by_id == director.pk
    assert sign_off.signer_roles == "Technical staff"
    assert signoffs.intact(sign_off)
    facts = signoffs.signed(sign_off)["record"]
    assert facts["document"]["number"] == "SOP-CHEM-012"
    assert facts["version"]["file"]["sha256"] == pdf.sha256

    document = fresh(document)
    services.schedule_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        effective_from=today,
        expected_revision=document.revision,
        reason="Release the approved document for use.",
    )
    version = fresh(version)
    assert version.status(today) == "effective"
    assert selectors.in_effect(today).get(document=document) == version

    # A second version, effective tomorrow, retires the first tomorrow.
    second = approved(lead, director, document, pdf, label="2")
    document = fresh(document)
    tomorrow = today + timedelta(days=1)
    services.schedule_version(
        actor=lead,
        document=document,
        version_id=second.pk,
        effective_from=tomorrow,
        expected_revision=document.revision,
        reason="Release the approved document for use.",
    )
    assert fresh(version).retired_on == tomorrow
    assert fresh(version).status(today) == "effective"
    assert fresh(version).status(tomorrow) == "retired"
    assert fresh(second).status(tomorrow) == "effective"
    with pytest.raises(ValidationError):  # a version is on its way until tomorrow
        upload(lead, document, pdf, label="3")
    document = fresh(document)
    with pytest.raises(ValidationError):  # and the document is not retired meanwhile
        services.retire_document(
            actor=lead,
            document=document,
            retired_on=tomorrow,
            reason="Replaced.",
            expected_revision=document.revision,
        )

    actions = list(
        AuditEvent.objects.filter(object_type="documents.document", object_id=str(document.pk))
        .order_by("occurred_at")
        .values_list("action", flat=True)
    )
    assert actions == [
        "document.created",
        "document.version_added",
        "document.version_submitted",
        "document.version_approved",
        "document.version_scheduled",
        "document.version_added",
        "document.version_submitted",
        "document.version_approved",
        "document.version_scheduled",
    ]
    for event in AuditEvent.objects.filter(object_type="documents.document"):
        assert "glucose-assay.pdf" not in str(event.before) + str(event.after)


@pytest.mark.django_db
def test_retiring_a_document_retires_its_version_in_effect(module_on, lead, director, team, pdf):
    today = timezone.localdate()
    document = new_document(lead, team)
    version = approved(lead, director, document, pdf)
    document = fresh(document)
    services.schedule_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        effective_from=today,
        expected_revision=document.revision,
        reason="Release the approved document for use.",
    )
    document = fresh(document)
    services.retire_document(
        actor=lead,
        document=document,
        retired_on=today,
        reason="No longer performed.",
        expected_revision=document.revision,
    )
    document, version = fresh(document), fresh(version)
    assert document.is_retired(today) and version.status(today) == "retired"
    with pytest.raises(ValidationError):
        upload(lead, document, pdf, label="2")


@pytest.mark.django_db
def test_only_supervisors_manage_and_only_holders_approve_their_type(
    module_on, lead, admin, tech, agent, director, policy_approver, team, pdf
):
    for account in (tech, agent, director, policy_approver):
        with pytest.raises(PermissionDenied):
            new_document(account, team, number=f"X-{account.pk}")
    document = new_document(admin, team)  # the admin role does a supervisor's work
    version = upload(lead, document, pdf)
    document = fresh(document)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    document = fresh(document)
    for account in (lead, admin, tech, policy_approver):
        with pytest.raises(PermissionDenied):
            services.approve_version(
                actor=account,
                document=document,
                version_id=version.pk,
                expected_revision=document.revision,
                reason="Checked the draft and its file.",
            )
    assert not SignOff.objects.exists()


@pytest.mark.django_db
def test_a_grant_without_a_role_approves_nothing(module_on, lead, make_user, team, pdf):
    loose = grant(make_user("loose"), "approve_procedures")
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    document = fresh(document)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    document = fresh(document)
    with pytest.raises(PermissionDenied):
        services.approve_version(
            actor=loose,
            document=document,
            version_id=version.pk,
            expected_revision=document.revision,
            reason="Checked the draft and its file.",
        )


@pytest.mark.django_db
def test_a_stale_revision_refuses_every_change(module_on, lead, director, team, pdf):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    stale = document.revision  # before the upload
    with pytest.raises(ValidationError, match="changed after you opened"):
        services.submit_version(
            actor=lead,
            document=fresh(document),
            version_id=version.pk,
            expected_revision=stale,
            reason="The draft is ready for approval.",
        )
    with pytest.raises(ValidationError, match="changed after you opened"):
        services.edit_document(
            actor=lead,
            document=fresh(document),
            title="Changed",
            owner_team=team,
            expected_revision=stale,
            reason="Correct the details of the synthetic document.",
        )
    document = fresh(document)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    with pytest.raises(ValidationError, match="changed after you opened"):
        services.approve_version(
            actor=director,
            document=fresh(document),
            version_id=version.pk,
            expected_revision=stale,
            reason="Checked the draft and its file.",
        )
    assert fresh(version).state == "in_review"


@pytest.mark.django_db
def test_a_title_changed_after_the_approval_page_was_drawn_refuses_the_signing(
    module_on, lead, director, team, pdf
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    document = fresh(document)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    drawn = fresh(document).revision
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose assay, hexokinase",
        owner_team=team,
        expected_revision=drawn,
        reason="Correct the details of the synthetic document.",
    )
    with pytest.raises(ValidationError):
        services.approve_version(
            actor=director,
            document=fresh(document),
            version_id=version.pk,
            expected_revision=drawn,
            reason="Checked the draft and its file.",
        )
    assert not SignOff.objects.exists()


@pytest.mark.django_db
def test_numbers_and_labels_are_unique_ignoring_case(module_on, lead, director, team, pdf):
    document = new_document(lead, team)
    with pytest.raises(ValidationError):
        new_document(lead, team, number="sop-chem-012")
    version = upload(lead, document, pdf, label="2.1")
    document = fresh(document)
    services.withdraw_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        reason="Wrong file.",
        expected_revision=document.revision,
    )
    # A withdrawn version's label can be used again.
    again = upload(lead, document, pdf, label="2.1")
    assert again.label == "2.1" and fresh(version).state == "withdrawn"


@pytest.mark.django_db
def test_an_approver_returns_a_version_sent_to_them_but_cannot_withdraw_a_draft(
    module_on, lead, director, team, pdf
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    document = fresh(document)
    with pytest.raises(PermissionDenied):
        services.withdraw_version(
            actor=director,
            document=document,
            version_id=version.pk,
            reason="Not ready.",
            expected_revision=document.revision,
        )
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    document = fresh(document)
    services.return_version(
        actor=director,
        document=document,
        version_id=version.pk,
        reason="Section 4 does not match the analyser's manual.",
        expected_revision=document.revision,
    )
    version = fresh(version)
    assert version.state == "withdrawn" and version.rejection.meaning == "rejected"
    assert services.decision_intact(version, version.rejection)


@pytest.mark.django_db
def test_the_database_keeps_versions_files_sign_offs_and_documents(
    module_on, lead, director, team, pdf
):
    document = new_document(lead, team)
    version = approved(lead, director, document, pdf)
    statements = [
        f"DELETE FROM documents_document WHERE id = {document.pk}",
        f"UPDATE documents_document SET number = 'OTHER' WHERE id = {document.pk}",
        f"DELETE FROM documents_version WHERE id = {version.pk}",
        f"UPDATE documents_version SET sha256 = repeat('0', 64) WHERE id = {version.pk}",
        f"UPDATE documents_version SET state = 'draft' WHERE id = {version.pk}",
        f"UPDATE documents_versionfile SET data = 'x' WHERE version_id = {version.pk}",
        f"DELETE FROM documents_versionfile WHERE version_id = {version.pk}",
        f"UPDATE core_signoff SET signer_name = 'Someone' WHERE id = {version.approval_id}",
        f"DELETE FROM core_signoff WHERE id = {version.approval_id}",
    ]
    for statement in statements:
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement)
    assert Document.objects.filter(pk=document.pk).exists()
    assert Version.objects.get(pk=version.pk).state == "approved"


@pytest.mark.django_db
def test_module_off_refuses_changes_and_reads(lead, team, pdf, module_on):
    module_on.is_enabled = False
    module_on.save()
    with pytest.raises(Http404):
        new_document(lead, team)
    with pytest.raises(Http404):
        selectors.staff_documents(lead)


@pytest.mark.django_db
def test_a_password_changed_after_the_check_refuses_the_signing(
    module_on, lead, director, team, pdf
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    document = fresh(document)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    checked = director.password
    director.set_password("another-synthetic-passphrase-1")
    director.save()
    document = fresh(document)
    with pytest.raises(ValidationError):
        services.approve_version(
            actor=director,
            document=document,
            version_id=version.pk,
            expected_revision=document.revision,
            password_hash=checked,
            reason="Checked the draft and its file.",
        )
    assert fresh(version).state == "in_review"
