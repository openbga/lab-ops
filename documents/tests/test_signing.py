"""Signed returns, independent decisions and approvals under the shared policy."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core import signing_policy, signoffs
from core.models import AuditEvent, SigningAttempts, SignOff
from documents import services
from documents.models import VersionState

from .conftest import grant, signed_submission
from .test_flow import fresh, new_document, upload

pytestmark = pytest.mark.django_db


@pytest.fixture
def pending(module_on, lead, team, pdf):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=fresh(document).revision,
        reason="The draft is ready for approval.",
    )
    return fresh(document), fresh(version)


def test_signed_return_keeps_reason_and_releases_label(pending, director, lead, pdf, client):
    document, version = pending
    url = reverse("documents:version-return", args=[document.pk, version.pk])
    client.force_login(director)
    detail = reverse("documents:detail", args=[document.pk])
    assert url in client.get(detail).content.decode()
    page = client.get(url)
    missing = client.post(url, signed_submission(page))
    assert "reason" in missing.context["form"].errors
    reason = "Correct the title of the example."
    done = client.post(url, {**signed_submission(missing), "reason": reason})
    assert done.status_code == 302
    row = fresh(version)
    assert row.state == VersionState.WITHDRAWN and not row.approval_id
    assert services.decision_intact(row, row.rejection)
    signature = row.rejection
    assert signature.meaning == "rejected" and signature.record_revision == document.revision
    assert signature.origin == "web" and signature.factors == ["username", "password"]
    assert signoffs.signed(signature)["record"]["reason"] == reason == row.withdrawal_reason
    event = AuditEvent.objects.get(action="document.version_returned")
    assert event.reason == reason and event.actor == director
    assert signature.pk == event.after["sign_off"]
    assert signature.signed_at == row.withdrawn_at
    assert "Rejected by" in client.get(detail).content.decode()
    assert upload(lead, fresh(document), pdf, label=row.label).pk != row.pk


def test_creator_and_uploader_need_independent_signer(module_on, lead, team, pdf, admin, director):
    creator = grant(lead, "approve_procedures")
    uploader = grant(admin, "approve_procedures")
    document = new_document(creator, team)
    version = upload(uploader, document, pdf)
    services.submit_version(
        actor=creator,
        document=document,
        version_id=version.pk,
        expected_revision=fresh(document).revision,
        reason="The draft is ready for approval.",
    )
    args = dict(
        document=document, version_id=version.pk, expected_revision=fresh(document).revision
    )
    for actor in (creator, uploader):
        with pytest.raises(ValidationError, match="did not work"):
            services.approve_version(actor=actor, reason="Checked the draft and its file.", **args)
        with pytest.raises(ValidationError, match="did not work"):
            services.return_version(actor=actor, reason="Revise.", **args)
    with pytest.raises(PermissionDenied):
        services.withdraw_version(actor=director, reason="Revise.", **args)
    policy = signing_policy.policy()
    values = signing_policy.values(policy)
    values["independent_kinds"].remove("document_approval")
    signing_policy.save_policy(
        actor=admin,
        new=values,
        expected_revision=policy.revision,
        reason="Synthetic test procedure.",
    )
    approval = services.approve_version(
        actor=creator, reason="Checked the draft and its file.", **args
    ).approval
    assert approval.policy_revision == 1 and approval.signed_by_id == creator.pk


def test_old_or_stale_return_form_never_writes(pending, director, client, lead):
    document, version = pending
    client.force_login(director)
    url = reverse("documents:version-return", args=[document.pk, version.pk])
    shown = signed_submission(
        client.get(url), reason="Reviewed the document and its current version."
    )
    shown["reason"] = "Please revise."
    old = shown.copy()
    del old["confirm_username"]
    assert client.post(url, old).status_code == 200
    services.withdraw_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="Duplicate.",
    )
    assert client.post(url, shown).status_code == 200
    assert not SigningAttempts.objects.exists() and not SignOff.objects.exists()
    assert not fresh(version).rejection_id


@pytest.mark.django_db(transaction=True)
def test_rollback_cannot_discard_a_signed_return(pending, director):
    document, version = pending
    returned = services.return_version(
        actor=director,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="Update the reagent name.",
    )
    current = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="Signed returns exist"):
            MigrationExecutor(connection).migrate([("documents", "0005_reading_roles")])
        assert fresh(version).rejection_id == returned.rejection_id
        assert services.decision_intact(fresh(version), returned.rejection)
    finally:
        MigrationExecutor(connection).migrate(current)
