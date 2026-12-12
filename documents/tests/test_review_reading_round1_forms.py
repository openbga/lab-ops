"""Open reading forms across ordinary account, document, assignment and laboratory-day changes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from accounts.models import SignInEvent
from accounts.tests.test_confirm_identity import account_change, page_data
from core import signoffs
from core.models import AuditEvent, SignOff
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from documents.tests.conftest import signed_submission

from .conftest import PASSWORD
from .test_concurrency import in_thread
from .test_reading_pages import acknowledge_url, digest_of, submit_offered, url
from .test_reading_requests import assign, release
from .test_review_reviews_round1_concurrent import backend_pid, wait_for_blocker
from .test_reviews import at, fresh, new_document
from .test_reviews_round1_resolution import browser, hidden

pytestmark = pytest.mark.django_db


@pytest.fixture
def issued(module_on, lead, director, team, pdf):
    doc = new_document(lead, team, number="SOP-REV-01")
    version = release(
        lead, director, doc, pdf, "1", services.laboratory_today() - timedelta(days=1)
    )
    return doc, version


@pytest.fixture
def assigned(issued, lead, tech):
    doc, version = issued
    assignment, _ = assign(lead, doc, person=tech)
    return doc, version, assignment, ReadingRequest.objects.get(version=version, person=tech)


@pytest.fixture
def account_admin(make_user):
    return make_user("review-account-editor", "admin", is_staff=True, is_superuser=True)


def signature(browser, url, opened, password=PASSWORD):
    return browser.post(
        url,
        signed_submission(
            opened, password, reason="Reviewed the document and its current version."
        ),
    )


def test_two_browsers_acknowledge_once_and_an_open_management_form_still_works(
    assigned, tech, lead
):
    doc, version, assignment, request = assigned
    address = acknowledge_url(doc, version)
    first, second, manager = browser(tech), browser(tech), browser(lead)
    first_form, second_form = first.get(address), second.get(address)
    removal = url("reading-remove", doc.pk, assignment.pk)
    revision = hidden(manager.get(removal), "expected_revision")

    assert signature(first, address, first_form).status_code == 302
    after = signature(second, address, second_form, password="synthetic-typing-error")
    assert after.status_code == 200
    assert reading.ACKNOWLEDGED in after.context["form"].non_field_errors()
    assert not submit_offered(after)
    assert not SignInEvent.objects.filter(user=tech, kind="reauth_failed").exists()
    signed = SignOff.objects.get(record_type=reading.SIGNED_RECORD, record_id=request.pk)
    assert fresh(request).sign_off_id == signed.pk and signoffs.intact(signed)
    assert fresh(doc).revision == revision
    assert (
        manager.post(
            removal, {"expected_revision": revision, "reason": "Rotation ended."}
        ).status_code
        == 302
    )
    assert fresh(request).sign_off_id == signed.pk


@pytest.mark.parametrize("change", ["retire", "replace", "title", "name"])
def test_open_acknowledgement_refuses_changed_facts_before_charging_a_password_attempt(
    assigned, lead, tech, director, team, pdf, account_admin, change
):
    doc, version, _, request = assigned
    reader = browser(tech)
    manager = browser(account_admin if change == "name" else lead)
    address = acknowledge_url(doc, version)
    opened = reader.get(address)
    if change == "name":
        response = account_change(manager, tech, first_name="Avery", confirm_password=PASSWORD)
    elif change == "title":
        edit = url("edit", doc.pk)
        payload = page_data(
            manager.get(edit).context["form"],
            title="Revised copy",
            reason="Clarify which copy is in effect.",
        )
        response = manager.post(edit, payload)
    elif change == "retire":
        retire = url("retire", doc.pk)
        payload = page_data(
            manager.get(retire).context["form"],
            retired_on=services.laboratory_today().isoformat(),
            reason="Withdraw this reading.",
        )
        response = manager.post(retire, payload)
    else:
        release(lead, director, doc, pdf, "2", services.laboratory_today())
    if change != "replace":
        assert response.status_code == 302

    answer = signature(reader, address, opened, password="synthetic-typing-error")
    assert answer.status_code == 200
    still_effective = change in ("title", "name")
    assert (services.SHOWN_CHANGED if still_effective else reading.LAPSED) in answer.context[
        "form"
    ].non_field_errors()
    assert submit_offered(answer) == still_effective
    assert fresh(request).sign_off_id is None
    assert not SignInEvent.objects.filter(user=tech, kind="reauth_failed").exists()
    if still_effective:
        assert digest_of(answer) != digest_of(opened)
        assert signature(reader, address, answer).status_code == 302
        signed = fresh(request).sign_off
        assert signoffs.intact(signed)
        assert signoffs.signed(signed)["record"]["document"]["title"] == fresh(doc).title
        assert signed.signer_name == signoffs.name_of(fresh(tech))


@pytest.mark.confirmation
def test_password_change_in_another_browser_invalidates_the_old_reading_session(assigned, tech):
    doc, version, _, request = assigned
    old, current = browser(tech), browser(tech)
    address = acknowledge_url(doc, version)
    opened = old.get(address)
    changed = "a synthetic password for this test"
    updated = current.post(
        reverse("account_change_password"),
        {
            "oldpassword": PASSWORD,
            "password1": changed,
            "password2": changed,
        },
    )
    assert updated.status_code == 302 and fresh(tech).check_password(changed)
    refused = signature(old, address, opened)
    assert refused.status_code == 302 and fresh(request).sign_off_id is None
    assert signature(current, address, current.get(address), password=changed).status_code == 302
    assert signoffs.intact(fresh(request).sign_off)


def test_assign_and_remove_keep_input_after_another_browser_changes_the_document(
    assigned, lead, admin, agent
):
    doc, _, assignment, _ = assigned
    first, second = browser(lead), browser(admin)
    assign_url = url("reading-assign", doc.pk)
    remove_url = url("reading-remove", doc.pk, assignment.pk)
    pending = page_data(
        first.get(assign_url).context["form"],
        person=agent.pk,
        reason="The new assignee needs the documented procedure.",
    )
    reason = "End this training rotation."
    remove = page_data(first.get(remove_url).context["form"], reason=reason)
    other = page_data(
        second.get(assign_url).context["form"],
        person=admin.pk,
        reason="The administrator needs the documented procedure.",
    )
    assert second.post(assign_url, other).status_code == 302
    for address, payload, field in [
        (assign_url, pending, "person"),
        (remove_url, remove, "reason"),
    ]:
        refused = first.post(address, payload)
        assert services.STALE in refused.context["form"].non_field_errors()
        assert str(hidden(refused, field)) == str(payload[field])
        assert int(hidden(refused, "expected_revision")) == fresh(doc).revision
    assert not ReadingAssignment.objects.filter(person=agent).exists()
    assert fresh(assignment).removed_at is None
    other_reason = "New workflow."
    other = page_data(second.get(remove_url).context["form"], reason=other_reason)
    assert second.post(remove_url, other).status_code == 302
    refused = first.post(remove_url, remove)
    assert refused.context["unavailable"] == reading.ALREADY_REMOVED
    assert fresh(assignment).removal_reason == other_reason
    assert AuditEvent.objects.filter(action="document.reading_unassigned").count() == 1


@pytest.mark.parametrize(
    ("target", "message"),
    [("team", "Choose an active team."), ("person", "Choose an active staff account.")],
)
def test_assign_explains_that_the_selected_target_became_inactive(
    issued, lead, account_admin, team, tech, target, message
):
    doc, _ = issued
    manager, editor = browser(lead), browser(account_admin)
    address = url("reading-assign", doc.pk)
    pending = page_data(
        manager.get(address).context["form"], **{target: team.pk if target == "team" else tech.pk}
    )
    if target == "person":
        changed = account_change(editor, tech, is_active="", confirm_password=PASSWORD)
        assert changed.status_code == 302 and not fresh(tech).is_active
    else:
        edit = reverse("teams:team-edit", args=[team.pk])
        update = page_data(editor.get(edit).context["form"], is_active="", reason="Team retired.")
        changed = editor.post(edit, update)
        assert changed.status_code == 302 and not fresh(team).is_active
    refused = manager.post(address, pending)
    assert (
        refused.status_code == 200 and not ReadingAssignment.objects.filter(document=doc).exists()
    )
    assert not ReadingRequest.objects.filter(version__document=doc).exists()
    assert list(refused.context["form"].errors[target]) == [message]


@pytest.mark.django_db(transaction=True)
def test_acknowledgement_rereads_the_signers_name_after_waiting_for_the_request(assigned, tech):
    doc, version, _, request = assigned
    address = acknowledge_url(doc, version)
    digest = digest_of(browser(tech).get(address))
    worker_pid = Queue()

    def sign():
        worker_pid.put(backend_pid())
        with pytest.raises(ValidationError) as refused:
            reading.acknowledge(
                actor=tech,
                document=doc,
                version_id=version.pk,
                password_hash=tech.password,
                shown_digest=digest,
                reason="Read the version before using it.",
            )
        return refused.value.messages

    with ThreadPoolExecutor(1) as worker:
        with transaction.atomic():
            ReadingRequest.objects.select_for_update().get(pk=request.pk)
            result = worker.submit(in_thread(sign))
            wait_for_blocker(worker_pid.get(timeout=10), backend_pid())
            tech.first_name = "Rory"
            tech.save(update_fields=["first_name"])
        assert result.result(timeout=12) == [services.SHOWN_CHANGED]
    assert fresh(request).sign_off_id is None


def test_crossing_the_retirement_midnight_rolls_back_the_signature_and_event(
    assigned, tech, lead, monkeypatch
):
    doc, version, _, request = assigned
    tomorrow = services.laboratory_today() + timedelta(days=1)
    services.retire_document(
        actor=lead,
        document=doc,
        expected_revision=fresh(doc).revision,
        retired_on=tomorrow,
        reason="End of procedure.",
    )
    sign_at = signoffs.sign

    def sign_on_retirement_day(**kwargs):
        with at(tomorrow):
            return sign_at(**kwargs)

    address = acknowledge_url(doc, version)
    digest = digest_of(browser(tech).get(address))
    monkeypatch.setattr(signoffs, "sign", sign_on_retirement_day)
    with pytest.raises(ValidationError, match=reading.LAPSED):
        reading.acknowledge(
            actor=tech,
            document=doc,
            version_id=version.pk,
            password_hash=tech.password,
            shown_digest=digest,
            reason="Read the version before using it.",
        )
    assert fresh(request).sign_off_id is None
    assert not SignOff.objects.filter(record_type=reading.SIGNED_RECORD).exists()
    assert not AuditEvent.objects.filter(action="document.reading_acknowledged").exists()
