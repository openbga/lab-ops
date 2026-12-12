"""Two staff members using checklist and unlink forms across a removal."""

from dataclasses import dataclass

import pytest
from django.contrib.messages import get_messages

from accounts.models import User
from core.models import AuditEvent
from internal_audits import services
from internal_audits.models import Answer, AuditStatus
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.test_pages import form_inputs, main, url
from internal_audits.tests.test_review_audits_round1_forms import (
    browser,
    submit,
)
from internal_audits.tests.test_review_audits_round1_forms import (
    linked as linked,
)
from internal_audits.tests.test_review_audits_round1_forms import (
    ongoing as ongoing,
)
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db
QUESTION_REMOVED = "This question was removed."
LINK_REMOVED = "This record is no longer linked to this finding."


@dataclass
class OpenForm:
    address: str
    person: User
    typed: dict
    removal_address: str
    removal_fields: dict
    message: str


ROUTES = ["question-edit", "question-answer", "question-remove", "finding-unlink"]


@pytest.fixture
def original(request, route, ongoing, sup, aud, manager):
    if route == "finding-unlink":
        finding, _, link = request.getfixturevalue("linked")
        address = url(route, ongoing.pk, finding.pk, link.pk)
        return OpenForm(
            address,
            manager,
            {"reason": "Different synthetic shipment."},
            address,
            {"reason": "Replaced by the follow-up on the next day."},
            LINK_REMOVED,
        )
    (question,) = go(
        services.add_questions,
        sup,
        ongoing,
        questions="Inspect the rota?",
        reason="Cover the planned checks.",
    )
    typed = {
        "question-edit": {"text": "Inspect the weekend rota?", "reference": "TEST-2"},
        "question-answer": {"answer": Answer.OBSERVATION, "note": "One shift changed."},
        "question-remove": {},
    }
    return OpenForm(
        url(route, ongoing.pk, question.pk),
        aud,
        typed[route],
        url("question-remove", ongoing.pk, question.pk),
        {},
        QUESTION_REMOVED,
    )


def history(audit):
    return list(
        AuditEvent.objects.filter(object_type="internal_audits.audit", object_id=str(audit.pk))
        .order_by("pk")
        .values_list("pk", flat=True)
    )


@pytest.mark.parametrize("route", ROUTES)
def test_previously_open_form_names_what_was_removed_on_submit(original, ongoing, sup):
    writer, colleague = browser(original.person), browser(sup)
    page = writer.get(original.address)
    assert page.status_code == 200
    submit(colleague, original.removal_address, **original.removal_fields)
    revision, events = fresh(ongoing).revision, history(ongoing)
    response = writer.post(original.address, {**form_inputs(page), **original.typed})
    assert response.status_code == 200
    assert fresh(ongoing).revision == revision and history(ongoing) == events
    visible = PostedControls(response).values
    assert original.typed.items() <= visible.items()
    errors = list(response.context["form"].non_field_errors())
    assert original.message in errors, errors


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("state", ["in-progress", "reported", "closed"])
def test_fresh_navigation_to_removed_item_returns_to_the_audit_with_reason(
    original, ongoing, sup, manager, state
):
    reader, colleague = browser(original.person), browser(sup)
    assert reader.get(original.address).status_code == 200
    submit(colleague, original.removal_address, **original.removal_fields)
    if state != "in-progress":
        prepare_and_sign(sup, ongoing, summary="Review complete.")
    if state == "closed":
        for finding in services.live_findings(ongoing):
            go(
                services.close_finding,
                sup,
                ongoing,
                finding=finding,
                note="Rechecked the rota.",
                reason="The correction has been checked.",
            )
        go(services.acknowledge, manager, ongoing, reason="I have reviewed the approved report.")
        assert fresh(ongoing).status == AuditStatus.CLOSED
    revision, events = fresh(ongoing).revision, history(ongoing)
    for method in ("head", "get"):
        response = getattr(reader, method)(original.address)
        assert response.status_code == 302
        assert response["Location"] == url("detail", ongoing.pk)
        assert "no-store" in response["Cache-Control"]
        if method == "head":
            assert response.content == b""
        assert original.message in [str(item) for item in get_messages(response.wsgi_request)]
        # Read the redirected page, as a browser does, to consume this request's notice.
        reader.get(response["Location"])
    assert fresh(ongoing).revision == revision and history(ongoing) == events


@pytest.mark.parametrize("route", ["question-edit", "question-answer", "finding-unlink"])
def test_session_copy_returns_once_with_its_original_revision_after_removal(original, ongoing, sup):
    writer, colleague = browser(original.person), browser(sup)
    page = writer.get(original.address)
    fields = keep_page(writer, original.person, page, original.typed)
    submit(colleague, original.removal_address, **original.removal_fields)
    revision, events = fresh(ongoing).revision, history(ongoing)
    # A HEAD and a prefetch can redirect without consuming the saved form.
    assert writer.head(original.address).status_code == 302
    assert writer.get(original.address, headers={"Sec-Purpose": "prefetch"}).status_code == 302
    restored = writer.get(original.address)
    visible = PostedControls(restored).values
    assert original.typed.items() <= visible.items()
    assert visible["expected_revision"] == fields["expected_revision"]
    assert int(visible["expected_revision"]) < revision
    assert "data-vr-kept-changed" in restored.text
    refused = writer.post(original.address, visible)
    assert refused.status_code == 200
    assert original.typed.items() <= PostedControls(refused).values.items()
    assert fresh(ongoing).revision == revision and history(ongoing) == events
    assert writer.get(original.address).status_code == 302


@pytest.mark.parametrize("route", ROUTES)
def test_added_question_leaves_another_items_form_stale_and_reopenable(original, ongoing, sup):
    writer, colleague = browser(original.person), browser(sup)
    fields = form_inputs(writer.get(original.address))
    submit(colleague, url("questions-add", ongoing.pk), questions="Check the other rota?")
    revision, events = fresh(ongoing).revision, history(ongoing)
    refused = writer.post(original.address, {**fields, **original.typed})
    assert refused.status_code == 200
    assert services.STALE in main(refused)
    assert original.message not in main(refused)
    assert fresh(ongoing).revision == revision and history(ongoing) == events
    assert writer.get(original.address).status_code == 200


def test_link_removed_and_relinked_has_its_own_remove_form(ongoing, linked, manager, sup):
    finding, nc, old_link = linked
    manager_browser, colleague = browser(manager), browser(sup)
    old_address = url("finding-unlink", ongoing.pk, finding.pk, old_link.pk)
    fields = form_inputs(manager_browser.get(old_address))
    submit(colleague, old_address, reason="The initial link needs review.")
    submit(colleague, url("finding-link", ongoing.pk, finding.pk), number=nc.number)
    new_link = services.live_links(finding).get()
    assert new_link.pk != old_link.pk
    revision, events = fresh(ongoing).revision, history(ongoing)
    response = manager_browser.post(old_address, {**fields, "reason": "First link reviewed."})
    assert response.status_code == 200
    assert PostedControls(response).values["reason"] == "First link reviewed."
    assert fresh(old_link).removal_reason == "The initial link needs review."
    assert fresh(new_link).removed_at is None
    assert fresh(ongoing).revision == revision and history(ongoing) == events
    assert manager_browser.get(old_address).status_code == 302
    new_address = url("finding-unlink", ongoing.pk, finding.pk, new_link.pk)
    assert manager_browser.get(new_address).status_code == 200
    submit(manager_browser, new_address, reason="The second review is now complete.")
    assert fresh(new_link).removal_reason == "The second review is now complete."
