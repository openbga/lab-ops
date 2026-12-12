"""Second confirmation of the controlled-document changes on synthetic records."""

import pytest
from django.utils.html import strip_tags

from core.models import AuditEvent
from documents import services
from documents.tests.conftest import signed_submission
from tests import test_review_controlled_documents as first_round
from tests import test_review_controlled_documents_verify as verification

at_stage = first_round.at_stage
director = first_round.director
lead = first_round.lead
make_user = first_round.make_user
module_on = first_round.module_on
pdf = first_round.pdf
plain_static_storage = first_round.plain_static_storage
quick_password_hasher = first_round.quick_password_hasher
team = first_round.team


@pytest.mark.django_db
def test_an_unchanged_title_and_team_preserve_the_revision_and_history(at_stage, lead, team):
    document, _ = at_stage("empty")
    original_revision = document.revision
    history = AuditEvent.objects.filter(
        object_type="documents.document", object_id=str(document.pk)
    )
    original_events = list(history.values_list("pk", flat=True))
    assert len(original_events) == 1
    saved, changed = services.edit_document(
        actor=lead,
        document=document,
        title=document.title,
        owner_team=team,
        expected_revision=original_revision,
        reason="Correct the details of the synthetic document.",
    )
    saved.refresh_from_db()
    assert not changed and saved.revision == original_revision
    assert list(history.values_list("pk", flat=True)) == original_events


@pytest.mark.django_db
@pytest.mark.parametrize("withdrawn", [False, True], ids=["still-in-review", "withdrawn"])
def test_approval_validation_points_only_to_fields_the_signer_can_use(
    at_stage, lead, director, withdrawn
):
    document, version = at_stage("in_review")
    signing = first_round.review_session(director)
    approve = first_round.document_url("version-approve", document, version)
    shown = signed_submission(
        signing.get(approve), password="", reason="Reviewed the document and its current version."
    )
    if withdrawn:
        managing = first_round.review_session(lead)
        withdraw = first_round.document_url("version-withdraw", document, version)
        other_revision = first_round.form_revision(managing.get(withdraw))
        result = managing.post(
            withdraw, {"expected_revision": other_revision, "reason": "Replace the sample copy."}
        )
        assert result.status_code == 302

    before = verification.doc_state(document)
    refused = signing.post(approve, shown)
    assert refused.status_code == 200 and verification.doc_state(document) == before
    body = verification.form_body(refused)
    words = " ".join(strip_tags(body).split())
    if withdrawn:
        assert "Only a version in review is approved." in words
        assert 'name="confirm_password"' not in body and 'type="submit"' not in body
        assert (
            "Check the highlighted field" not in words and "Type the passwords again." not in words
        ), words
    else:
        assert 'name="confirm_password"' in body and 'type="submit"' in body
        assert "Enter your password to sign this approval." in words
