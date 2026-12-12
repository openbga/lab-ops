"""The removal notice on real checklist and unlink forms, retries and restored drafts."""

from unittest.mock import patch

import pytest

from core.models import AuditEvent
from internal_audits import services
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_pages import form_inputs, main, url
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from internal_audits.tests.test_review_audits_round1_forms import linked as linked
from internal_audits.tests.test_review_audits_round1_forms import ongoing as ongoing
from internal_audits.tests.test_review_audits_round2_forms import ROUTES, history
from internal_audits.tests.test_review_audits_round2_forms import original as original
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db

ACTIONS = {
    "question-edit": ("update_question", "internal_audit.question_updated"),
    "question-answer": ("answer_question", "internal_audit.question_answered"),
    "question-remove": ("remove_question", "internal_audit.question_removed"),
    "finding-unlink": ("unlink_record", "internal_audit.finding_unlinked"),
}


@pytest.mark.parametrize("route", ROUTES)
def test_removed_notice_survives_a_retry_without_calling_the_mutation(
    route, original, ongoing, sup
):
    writer, colleague = browser(original.person), browser(sup)
    opened = writer.get(original.address)
    controls = PostedControls(opened).values
    submit(colleague, original.removal_address, **original.removal_fields)
    revision, events = fresh(ongoing).revision, history(ongoing)

    # A writer may complete the missing input and try again on the returned form.
    drafts = {
        "question-edit": {"text": "", "reference": "RQ-17, checklist"},
        "question-answer": {"note": "Second shift\nconfirmed receipt."},
        "question-remove": {},
        "finding-unlink": {"reason": ""},
    }
    service = ACTIONS[route][0]
    with patch.object(services, service, wraps=getattr(services, service)) as mutation:
        for draft in (drafts[route], original.typed):
            response = writer.post(original.address, {**controls, **draft})
            assert response.status_code == 200
            assert original.message in main(response)
            assert list(response.context["form"].non_field_errors()).count(original.message) == 1
            returned = PostedControls(response).values
            assert draft.items() <= returned.items()
            assert returned["expected_revision"] == controls["expected_revision"]
            controls = returned
        mutation.assert_not_called()
    assert fresh(ongoing).revision == revision and history(ongoing) == events


@pytest.mark.parametrize("route", ROUTES)
def test_another_questions_removal_does_not_label_this_form_as_removed(
    route, original, ongoing, sup
):
    (other,) = go(
        services.add_questions,
        sup,
        ongoing,
        questions="Are dispatch logs dated?",
        reason="Cover the planned checks.",
    )
    writer, colleague = browser(original.person), browser(sup)
    old_controls = form_inputs(writer.get(original.address))
    submit(colleague, url("question-remove", ongoing.pk, other.pk))
    revision, events = fresh(ongoing).revision, history(ongoing)

    refused = writer.post(original.address, {**old_controls, **original.typed})
    assert refused.status_code == 200
    assert services.STALE in main(refused) and original.message not in main(refused)
    assert original.typed.items() <= PostedControls(refused).values.items()
    assert fresh(ongoing).revision == revision and history(ongoing) == events
    saved = submit(writer, original.address, **original.typed)
    assert saved["Location"] == url("detail", ongoing.pk)
    assert fresh(ongoing).revision == revision + 1
    (event_id,) = set(history(ongoing)) - set(events)
    event = AuditEvent.objects.get(pk=event_id)
    assert (event.action, event.actor_id) == (ACTIONS[route][1], original.person.pk)


@pytest.mark.parametrize(
    ("route", "draft", "missing"),
    [
        ("question-edit", {"text": "", "reference": "Receiving / item 12"}, "text"),
        ("question-answer", {"note": "Logs agree with the\nreceiving worksheet."}, "answer"),
    ],
    ids=["question-edit", "question-answer"],
)
def test_restored_incomplete_checklist_draft_still_names_its_removed_question(
    original, ongoing, sup, draft, missing
):
    writer, colleague = browser(original.person), browser(sup)
    opened = writer.get(original.address)
    initial = keep_page(writer, original.person, opened, draft)
    submit(colleague, original.removal_address, **original.removal_fields)
    revision, events = fresh(ongoing).revision, history(ongoing)

    restored = PostedControls(writer.get(original.address)).values
    assert restored["expected_revision"] == initial["expected_revision"]
    assert draft.items() <= restored.items()
    response = writer.post(original.address, restored)
    assert response.context["form"].has_error(missing, "required")
    assert original.message in main(response)
    assert draft.items() <= PostedControls(response).values.items()
    assert fresh(ongoing).revision == revision and history(ongoing) == events
