"""A private register, scoped choices and fresh staff signatures through the browser routes."""

from datetime import timedelta

import pytest
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains, assertRedirects

from accounts.models import User
from core.models import AuditEvent
from documents.services import laboratory_today
from documents.tests.conftest import PASSWORD, signed_submission
from training.declarations import services, signing
from training.declarations.models import DeclarationAssignment, DeclarationReview
from training.personnel.services import set_supervisor

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

DISCLOSURE = "I volunteer for Example Dispatch."
NOTE = "The coordinator will check the rota."


def url(name, *records):
    return reverse(f"training:declarations:{name}", args=[row.pk for row in records])


def lookup():
    return reverse("lookup", args=["declaration-people"])


def fields(**updates):
    return {
        "title": "Dispatch impartiality",
        "statement": "I will disclose  any interests.\nI will keep records private.",
        "repeat_months": 3,
        "first_due_on": laboratory_today() + timedelta(days=5),
        **updates,
    }


@pytest.fixture
def assigned(admin, lead, tech):
    set_supervisor(
        actor=admin,
        person=tech,
        supervisor=lead,
        expected_revision=0,
        reason="Dispatch coordinator.",
    )
    return services.assign(actor=lead, people=[tech], **fields())[0]


def disclose(client, assignment):
    client.force_login(assignment.person)
    path = url("sign", assignment)
    submission = signed_submission(client.get(path))
    result = client.post(path, submission | {"has_interest": "yes", "disclosure": DISCLOSURE})
    assertRedirects(result, url("detail", assignment))
    return assignment.responses.get()


def test_manager_assigns_separately_and_only_within_live_scope(client, admin, lead, tech, assigned):
    client.force_login(lead)
    assertContains(client.get(url("assign")), lookup())
    assert client.get(lookup()).json() == {
        "results": [{"value": str(tech.pk), "text": tech.username}],
        "more": False,
    }
    data = fields(people=[tech.pk, admin.pk], title="Dispatch confidentiality")
    response = client.post(url("assign"), data)
    assert "people" in response.context["form"].errors
    assertContains(response, data["title"])
    assert DeclarationAssignment.objects.count() == 1
    duplicate = client.post(url("assign"), fields(people=[tech.pk]))
    assert "title" in duplicate.context["form"].errors
    client.force_login(admin)
    assertRedirects(client.post(url("assign"), data), url("list"))
    assert DeclarationAssignment.objects.filter(title=data["title"]).count() == 2
    client.force_login(tech)
    assert client.get(lookup()).status_code == 403
    assert client.post(url("assign"), data).status_code == 403
    response = client.get(url("list"), {"sort": "-number"})
    assert len(response.context["page_obj"]) == 2
    assertNotContains(response, f'href="{url("assign")}"')
    result = client.get(url("list"), {"q": assigned.number.lower(), "status": "unsigned"})
    assert list(result.context["page_obj"]) == [assigned]
    assert not client.get(url("list"), {"status": "invalid"}).context["page_obj"]


def test_signing_shows_exact_statement_keeps_answers_and_discards_secrets(client, tech, assigned):
    client.force_login(tech)
    path = url("sign", assigned)
    page = client.get(path)
    for value in (assigned.statement, assigned.number, signing.INTENT, tech.username):
        assertContains(page, value)
    assert "reason" not in page.context["form"].fields
    data = signed_submission(page)
    for answers, error in (
        ({}, "has_interest"),
        ({"has_interest": "yes"}, "disclosure"),
        ({"has_interest": "no", "disclosure": DISCLOSURE}, "disclosure"),
    ):
        result = client.post(path, data | answers)
        assert error in result.context["form"].errors
        assertNotContains(result, PASSWORD)
    data.update(has_interest="yes", disclosure=DISCLOSURE)
    wrong = client.post(path, data | {"confirm_password": "wrong-passphrase"})
    assertContains(wrong, "Incorrect password.")
    assertContains(wrong, DISCLOSURE)
    assertNotContains(wrong, "wrong-passphrase")
    assertNotContains(wrong, f'value="{tech.username}"')
    assert not assigned.responses.exists()
    assertRedirects(client.post(path, data), url("detail", assigned))
    assigned.refresh_from_db()
    response = assigned.responses.get()
    assert signing.intact(response)
    assert response.sign_off.signer_username == tech.username
    receipt = client.get(url("detail", assigned))
    assertContains(receipt, DISCLOSURE)
    assertContains(receipt, "Acknowledged by")
    assertNotContains(receipt, url("review", assigned, response))
    assertNotContains(receipt, url("stop", assigned))
    assertContains(receipt, reverse("record_history:detail", args=[signing.KIND, assigned.pk]))
    duplicate = client.post(path, data)
    assertContains(duplicate, "The signing details changed")
    assert assigned.responses.count() == 1


def test_stale_preview_history_or_identity_needs_fresh_signature(client, tech, assigned):
    client.force_login(tech)
    path = url("sign", assigned)
    data = signed_submission(client.get(path)) | {"has_interest": "no"}
    for key in ("history_boundary", "shown_digest"):
        page = client.post(path, data | {key: "0" * 64})
        assert page.context["form"].errors
        assertNotContains(page, PASSWORD)
        assertContains(page, data[key])
    tech.first_name = "Newname"
    tech.save(update_fields=["first_name"])
    page = client.post(path, data)
    assertContains(page, "The signing details changed")
    assertContains(page, tech.first_name)
    assert not assigned.responses.exists()
    assert AuditEvent.objects.filter(action="signing.refused", actor=tech).count() == 3
    corrected = signed_submission(page) | {"has_interest": "no"}
    assertRedirects(client.post(path, corrected), url("detail", assigned))


def test_review_remains_after_early_signature_stop_and_departure(client, lead, assigned, tech):
    first = disclose(client, assigned)
    path = url("sign", assigned)
    page = client.get(path)
    assert "reason" in page.context["form"].fields
    data = signed_submission(page) | {"has_interest": "no"}
    assert "reason" in client.post(path, data).context["form"].errors
    assertRedirects(
        client.post(path, data | {"reason": "I left the group."}), url("detail", assigned)
    )
    second = assigned.responses.last()
    review = url("review", assigned, first)
    assert client.post(review, {"note": NOTE, "expected_revision": 3}).status_code == 404
    client.force_login(lead)
    assert client.get(path).status_code == 404
    assert client.get(url("review", assigned, second)).status_code == 404
    assertContains(client.get(review), DISCLOSURE)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    stop = url("stop", assigned)
    assert "reason" in client.post(stop, {"expected_revision": 3}).context["form"].errors
    assertRedirects(
        client.post(stop, {"expected_revision": 3, "reason": "Retired policy."}),
        url("detail", assigned),
    )
    filters = {"review": "pending", "status": "stopped"}
    register = client.get(url("list"), filters)
    assert list(register.context["page_obj"]) == [assigned]
    assertNotContains(register, DISCLOSURE)
    assertContains(client.get(url("detail", assigned)), review)
    stale = client.post(review, {"note": NOTE, "expected_revision": 3})
    assertContains(stale, "This declaration changed")
    assertContains(stale, NOTE)
    assert not DeclarationReview.objects.exists()
    assert "note" in client.post(review, {"expected_revision": 4}).context["form"].errors
    assertRedirects(
        client.post(review, {"note": NOTE, "expected_revision": 4}), url("detail", assigned)
    )
    assert not client.get(url("list"), filters).context["page_obj"]
    assertContains(client.get(url("detail", assigned)), NOTE)
    assertContains(client.get(review), "already been reviewed")
    assert first.review.reviewed_by == lead


def test_supervisor_reassignment_revokes_open_dialogs_and_register(
    client, lead, admin, tech, assigned, make_user
):
    response = disclose(client, assigned)
    review = url("review", assigned, response)
    client.force_login(lead)
    assertContains(client.get(review), DISCLOSURE)
    replacement = make_user("replacement", "supervisor")
    set_supervisor(
        actor=admin, person=tech, supervisor=replacement, expected_revision=1, reason="New team."
    )
    assertNotContains(client.get(url("list")), assigned.title)
    for path in (url("detail", assigned), review, url("stop", assigned)):
        denied = client.get(path, HTTP_X_VR_FORM="1")
        assert denied.status_code == 404
        assert DISCLOSURE.encode() not in denied.content
    assert client.post(review, {"expected_revision": 2, "note": NOTE}).status_code == 404
    assert client.get(lookup()).status_code == 403
    client.force_login(replacement)
    assertContains(client.get(review), DISCLOSURE)
    assert not DeclarationReview.objects.exists()


def test_only_assignee_signs_and_admin_cannot_review_own_interest(client, admin, assigned):
    client.force_login(admin)
    other = url("sign", assigned)
    assert client.get(other).status_code == 404
    assert client.post(other, {}).status_code == 404
    own = services.assign(actor=admin, people=[admin], **fields())[0]
    response = disclose(client, own)
    review = url("review", own, response)
    assertNotContains(client.get(url("detail", own)), review)
    assert client.get(review).status_code == 403
    assert client.post(review, {"expected_revision": 2, "note": NOTE}).status_code == 403
    assert client.get(url("review", assigned, response)).status_code == 404


def test_training_switch_and_identity_guard_pages_and_picker(
    client, portal, admin, assigned, make_user, module_on
):
    for user in (portal, make_user("no-role")):
        client.force_login(user)
        for path in (url("list"), url("assign"), lookup(), url("detail", assigned)):
            denied = client.get(path)
            assert denied.status_code in (403, 404)
            assert assigned.title.encode() not in denied.content
    client.force_login(admin)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    for path in (
        url("list"),
        url("assign"),
        url("detail", assigned),
        url("sign", assigned),
        url("stop", assigned),
    ):
        assert client.get(path).status_code == 404
    assert client.get(lookup()).status_code == 403


def test_recipient_lookup_pages_and_excludes_inactive_staff(client, admin, make_user):
    client.force_login(admin)
    make_user("dispatch-old", "technical", is_active=False)
    User.objects.create_user("dispatch-bot", is_machine=True, is_active=False)
    for i in range(21):
        make_user(f"dispatch-{i:02}", "technical")
    first = client.get(lookup(), {"q": "dispatch"}).json()
    last = client.get(lookup(), {"q": "dispatch", "page": 2}).json()
    assert first["more"] and not last["more"]
    assert [row["text"] for row in first["results"] + last["results"]] == [
        f"dispatch-{i:02}" for i in range(21)
    ]


def test_stopped_assignment_keeps_unsaved_answers_without_another_credential_prompt(
    client, lead, assigned
):
    disclose(client, assigned)
    path = url("sign", assigned)
    data = signed_submission(client.get(path), reason="Updated role.")
    services.stop(actor=lead, assignment=assigned, expected_revision=2, reason="Change of terms.")
    blocked = client.post(path, data | {"has_interest": "yes", "disclosure": "New interest."})
    for text in ("You can no longer sign", "New interest.", "Updated role."):
        assertContains(blocked, text)
    for secret in (PASSWORD, 'name="confirm_password"', 'name="confirm_username"'):
        assertNotContains(blocked, secret)
    assert assigned.responses.count() == 1


def test_earliest_pending_review_is_reachable_across_response_pages(
    client, assigned, tech, lead, monkeypatch
):
    first = disclose(client, assigned)
    assigned.refresh_from_db()
    for index in range(10):
        last = signing.sign(
            actor=tech,
            assignment=assigned,
            expected_revision=assigned.revision,
            shown_digest=signing.preview(assigned, tech)["digest"],
            proof=None,
            has_interest=index == 9,
            disclosure="New advisory role." if index == 9 else "",
            reason="Update the dispatch record.",
        )
        assigned = last.assignment
    client.force_login(lead)
    path = url("detail", assigned)
    page = client.get(path)
    assertNotContains(page, DISCLOSURE)
    assertContains(page, url("review", assigned, first))
    assertContains(page, url("review", assigned, last))
    assertContains(client.get(path, {"responses": 2}), DISCLOSURE)

    intact = signing.intact
    monkeypatch.setattr(signing, "intact", lambda row: row.pk != first.pk and intact(row))
    unavailable = client.get(path)
    assertContains(unavailable, "Review unavailable")
    assertNotContains(unavailable, url("review", assigned, first))
    assertContains(unavailable, url("review", assigned, last))


def test_stop_during_signing_renders_latest_state_and_keeps_the_disclosure(
    client, assigned, tech, lead, monkeypatch
):
    client.force_login(tech)
    path = url("sign", assigned)
    post = signed_submission(client.get(path))
    original = signing.sign

    def stop_before_signing(**values):
        services.stop(actor=lead, assignment=assigned, expected_revision=1, reason="New terms.")
        return original(**values)

    monkeypatch.setattr(signing, "sign", stop_before_signing)
    result = client.post(path, post | {"has_interest": "yes", "disclosure": DISCLOSURE})
    assertContains(result, "You can no longer sign")
    assertContains(result, DISCLOSURE)
    assertNotContains(result, PASSWORD)
    assert not assigned.responses.exists()
