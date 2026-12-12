"""Open question and follow-up forms across a removal, with two authorized staff members."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.db import transaction

from core.models import AuditEvent
from internal_audits import services
from internal_audits.models import AuditStatus
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.test_pages import form_inputs
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from internal_audits.tests.test_review_audits_round1_forms import linked as linked
from internal_audits.tests.test_review_audits_round1_forms import ongoing as ongoing
from internal_audits.tests.test_review_audits_round2_forms import ROUTES, history
from internal_audits.tests.test_review_audits_round2_forms import original as original
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit as in_thread
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("route", "required", "draft"),
    [
        ("question-edit", "text", {"text": "", "reference": "SOP-ROT-27"}),
        ("question-answer", "answer", {"note": "Checked the weekend rota."}),
        ("finding-unlink", "reason", {"reason": ""}),
    ],
    ids=["question-edit", "question-answer", "finding-unlink"],
)
def test_incomplete_draft_names_the_item_removed_before_submission(
    original, ongoing, sup, required, draft
):
    writer, colleague = browser(original.person), browser(sup)
    opened = form_inputs(writer.get(original.address))
    submit(colleague, original.removal_address, **original.removal_fields)
    revision, events = fresh(ongoing).revision, history(ongoing)

    response = writer.post(original.address, {**opened, **draft})

    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    form = response.context["form"]
    assert form.has_error(required, "required")
    assert draft.items() <= PostedControls(response).values.items()
    assert fresh(ongoing).revision == revision and history(ongoing) == events
    assert original.message in list(form.non_field_errors())


@pytest.mark.parametrize("route", ["question-edit", "question-answer", "finding-unlink"])
@pytest.mark.parametrize("final_state", [AuditStatus.REPORTED, AuditStatus.CLOSED])
def test_restored_draft_still_names_the_removed_item_after_reporting(
    original, ongoing, sup, manager, final_state
):
    writer, colleague = browser(original.person), browser(sup)
    opened = writer.get(original.address)
    original_controls = keep_page(writer, original.person, opened, original.typed)
    submit(colleague, original.removal_address, **original.removal_fields)
    prepare_and_sign(sup, ongoing, summary="Weekend handover review complete.")
    if final_state == AuditStatus.CLOSED:
        for finding in services.live_findings(ongoing):
            go(
                services.close_finding,
                sup,
                ongoing,
                finding=finding,
                note="Rechecked the label.",
                reason="The correction has been checked.",
            )
        go(services.acknowledge, manager, ongoing, reason="I have reviewed the approved report.")
    assert fresh(ongoing).status == final_state
    revision, events = fresh(ongoing).revision, history(ongoing)

    restored = writer.get(original.address)
    controls = PostedControls(restored).values
    assert original.typed.items() <= controls.items()
    assert controls["expected_revision"] == original_controls["expected_revision"]
    assert int(controls["expected_revision"]) < revision
    response = writer.post(original.address, controls)
    assert original.message in list(response.context["form"].non_field_errors())
    assert original.typed.items() <= PostedControls(response).values.items()
    assert writer.get(original.address).status_code == 302
    assert fresh(ongoing).revision == revision and history(ongoing) == events


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_overlapping_removal_and_submission_keep_only_the_committed_change(
    route, original, ongoing, sup, commit
):
    writer, colleague = browser(original.person), browser(sup)
    fields = form_inputs(writer.get(original.address))
    remove_fields = form_inputs(colleague.get(original.removal_address))
    before = fresh(ongoing).revision
    events = history(ongoing)

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            removed = colleague.post(
                original.removal_address, {**remove_fields, **original.removal_fields}
            )
            assert removed.status_code == 302
            removal_events = history(ongoing)
            pid, submission = in_thread(
                pool, partial(writer.post, original.address, {**fields, **original.typed})
            )
            assert wait_until_finished_or_blocked(pid, submission) == "blocked"
            if not commit:
                transaction.set_rollback(True)
        response = submission.result(timeout=15)

    assert fresh(ongoing).revision == before + 1
    saved_events = history(ongoing)
    (event_id,) = set(saved_events) - set(events)
    event = AuditEvent.objects.get(pk=event_id)
    assert len(saved_events) == len(events) + 1
    if commit:
        # The POST can already have read the live item before the removal became visible.
        assert response.status_code == 200
        errors = list(response.context["form"].non_field_errors())
        assert services.STALE in errors or original.message in errors
        assert original.typed.items() <= PostedControls(response).values.items()
        assert saved_events == removal_events
        assert event.actor_id == sup.pk
    else:
        assert response.status_code == 302
        assert saved_events != removal_events
        assert event.actor_id == original.person.pk
        expected = {
            "question-edit": "internal_audit.question_updated",
            "question-answer": "internal_audit.question_answered",
            "question-remove": "internal_audit.question_removed",
            "finding-unlink": "internal_audit.finding_unlinked",
        }
        assert event.action == expected[route]
        if route == "finding-unlink":
            assert event.reason == original.typed["reason"]
