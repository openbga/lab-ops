"""Round-three regressions for the evidence on an action verification."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import Client
from django.urls import reverse

from accounts.models import KeptDraft
from core.models import AuditEvent
from desk.tests.test_kept_typing import browser_for, end_open
from links import services as link_services
from links.tests.conftest import lis as lis
from nonconformance import capa_services, views
from nonconformance.models import CapaActionState
from nonconformance.tests import conftest as people
from nonconformance.tests import test_capa_evidence as evidence
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests import test_kept_typing as typing
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls
from nonconformance.tests.test_signed_closing import hidden, page_of
from tests.signing_helpers import signing_data
from tests.test_review_capa_evidence import _while_first_is_uncommitted

pytestmark = pytest.mark.django_db

admin = people.admin
agent = people.agent
clinic = people.clinic
lead = people.lead
lead2 = people.lead2
make_user = people.make_user
module_on = people.module_on
no_role = people.no_role
plain_static_storage = people.plain_static_storage
portal = people.portal
quick_password_hasher = people.quick_password_hasher
tech = people.tech
ctx = plan.ctx
helper = plan.helper
manager = evidence.manager
world = evidence.world


def verify_address(world):
    return reverse("nonconformance:capa-action-verify", args=[world.capa.pk, world.action.pk])


def signed_in_as(user):
    client = Client()
    client.force_login(user)
    return client


def correct_review_label(editor, row, label):
    address = reverse("link_records:link-edit", args=[row.link_id])
    fields = PostedControls(editor.get(address)).values
    corrected = editor.post(
        address,
        {**fields, "display_label": label, "reason": "Correct the dispatch register label."},
    )
    assert corrected.status_code == 302
    row.link.refresh_from_db()
    assert row.link.display_label == label


def test_return_after_an_evidence_correction_shows_the_reason_to_the_action_person(world):
    original = "Delivery worksheet awaiting review"
    corrected = "Delivery worksheet missing receiver initials"
    row = evidence.link_record(world, display_label=original)
    done = evidence.finished(world)
    verifier = signed_in_as(world.agent)
    editor = signed_in_as(world.lead)
    address = verify_address(world)
    drawn = verifier.get(address)
    assert original in page_of(drawn)
    correct_review_label(editor, row, corrected)
    reason = "Please add the receiver initials."
    revision = plan.rev(world)
    refused = verifier.post(
        address,
        {
            **PostedControls(drawn).values,
            "result": "not_verified",
            "note": reason,
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert refused.status_code == 200
    assert capa_services.EVIDENCE_CHANGED in refused.context["form"].non_field_errors()
    assert corrected in page_of(refused) and original not in page_of(refused)
    retry = PostedControls(refused).values
    assert retry["result"] == "not_verified" and retry["note"] == reason
    assert plan.fresh(world.action).state == CapaActionState.DONE
    assert plan.rev(world) == revision
    assert (
        verifier.post(
            address,
            {
                **retry,
                **signing_data(world.agent, PASSWORD),
            },
        ).status_code
        == 302
    )
    returned = plan.fresh(world.action)
    assert returned.state == CapaActionState.OPEN and returned.returned_by == world.agent
    assert returned.return_reason == reason and returned.returned_finish_note == done.finish_note
    assert plan.rev(world) == revision + 1
    done_url = reverse("nonconformance:capa-action-done", args=[world.capa.pk, returned.pk])
    assigned = signed_in_as(world.tech)
    reopened = assigned.get(done_url)
    assert all(value in page_of(reopened) for value in (corrected, reason, done.finish_note))
    completed = assigned.post(
        done_url, {**PostedControls(reopened).values, "note": "Receiver initialled the worksheet."}
    )
    assert completed.status_code == 302
    final = verifier.get(address)
    assert corrected in page_of(final) and "Receiver initialled the worksheet." in page_of(final)
    assert (
        verifier.post(
            address,
            {
                **PostedControls(final).values,
                "result": "verified",
                "note": "Initials checked.",
                **signing_data(world.agent, PASSWORD),
            },
        ).status_code
        == 302
    )
    assert plan.fresh(world.action).state == CapaActionState.VERIFIED


def test_withdrawal_between_review_and_return_requires_reopening_verify(world):
    [stored] = evidence.add_files(world)
    evidence.finished(world)
    verifier = signed_in_as(world.agent)
    supervisor = signed_in_as(world.lead)
    address = verify_address(world)
    opened = verifier.get(address)
    download = evidence.route_url(world, "download", stored=stored)
    assert download in page_of(opened)
    revision = plan.rev(world)
    withdraw = evidence.route_url(world, "withdraw", stored=stored)
    saved = supervisor.post(
        withdraw, {**PostedControls(supervisor.get(withdraw)).values, "reason": "Wrong receipt."}
    )
    assert saved.status_code == 302 and plan.fresh(stored).is_withdrawn
    reason = "Attach the signed receipt for this shift."
    attempted = verifier.post(
        address,
        {
            **PostedControls(opened).values,
            "result": "not_verified",
            "note": reason,
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert attempted.status_code == 200
    assert capa_services.STALE in attempted.context["form"].non_field_errors()
    assert PostedControls(attempted).values["note"] == reason
    assert plan.fresh(world.action).state == CapaActionState.DONE
    assert plan.rev(world) == revision + 1
    refreshed = verifier.get(address)
    assert stored.original_name in page_of(refreshed) and "Withdrawn" in page_of(refreshed)
    assert download not in page_of(refreshed)
    assert (
        PostedControls(refreshed).values["shown_evidence"]
        != (PostedControls(opened).values["shown_evidence"])
    )
    accepted = verifier.post(
        address,
        {
            **PostedControls(refreshed).values,
            "result": "not_verified",
            "note": reason,
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert accepted.status_code == 302 and plan.fresh(world.action).return_reason == reason


@pytest.mark.parametrize("later_edit", [False, True], ids=["unchanged", "changed-back"])
def test_verification_uses_the_evidence_displayed_beside_a_result_field_error(world, later_edit):
    original = "Checklist awaiting approval"
    approved = "Checklist approved for dispatch"
    row = evidence.link_record(world, display_label=original)
    evidence.finished(world)
    verifier = signed_in_as(world.agent)
    editor = signed_in_as(world.lead)
    address = verify_address(world)
    opened = verifier.get(address)
    assert original in page_of(opened)
    correct_review_label(editor, row, approved)
    note = "Checked the dispatch checklist."
    # The shared form uses novalidate. Omitting the result draws a normal field error.
    response = verifier.post(
        address,
        {
            **PostedControls(opened).values,
            "note": note,
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert response.status_code == 200
    assert "Choose whether it is verified." in response.context["form"].errors["result"]
    assert approved in page_of(response) and original not in page_of(response)
    retry = PostedControls(response).values
    assert retry["note"] == note
    revision = plan.rev(world)
    if later_edit:
        correct_review_label(editor, row, original)
    saved = verifier.post(
        address,
        {
            **retry,
            "result": "verified",
            **signing_data(world.agent, PASSWORD),
        },
    )
    state = plan.fresh(world.action).state
    if saved.status_code == 200:
        assert capa_services.EVIDENCE_CHANGED in saved.context["form"].non_field_errors()
    if later_edit:
        assert (saved.status_code, state) == (200, CapaActionState.DONE)
        assert plan.rev(world) == revision
    else:
        assert (saved.status_code, state) == (302, CapaActionState.VERIFIED)
        assert plan.rev(world) == revision + 1


@pytest.mark.django_db(transaction=True)
def test_retry_after_evidence_refusal_compares_the_label_on_the_returned_page(world, monkeypatch):
    row = evidence.link_record(world, display_label="Initial dispatch record")
    evidence.finished(world)
    verifier = signed_in_as(world.agent)
    editor = signed_in_as(world.lead)
    address = verify_address(world)
    initial = PostedControls(verifier.get(address)).values
    pending = "Dispatch record pending review"
    approved = "Dispatch record approved"
    correct_review_label(editor, row, pending)
    revision = plan.rev(world)
    pid = Queue()

    def edit():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid.put(cursor.fetchone()[0])
            link_services.update_link(
                actor=world.lead,
                link_id=row.link_id,
                expected_revision=row.link.revision,
                display_label=approved,
                reason="Review completed.",
            )
        finally:
            connections.close_all()

    render = views.render
    with ThreadPoolExecutor(max_workers=1) as pool:
        edited = None

        def render_during_edit(*args, **kwargs):
            # Let the independent edit commit, or reach a lock held by this request,
            # as the refused form is about to be drawn.
            nonlocal edited
            edited = pool.submit(edit)
            worker = pid.get(timeout=10)
            deadline = monotonic() + 10
            with connection.cursor() as cursor:
                while not edited.done():
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [worker])
                    if cursor.fetchone()[0]:
                        break
                    assert monotonic() < deadline, "The edit neither completed nor reached a lock."
                    sleep(0.01)
            return render(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(views, "render", render_during_edit)
            refused = verifier.post(
                address,
                {
                    **initial,
                    "result": "verified",
                    "note": "Reviewed.",
                    **signing_data(world.agent, PASSWORD),
                },
            )
        assert edited is not None
        edited.result(timeout=10)
    assert refused.status_code == 200
    assert capa_services.EVIDENCE_CHANGED in refused.context["form"].non_field_errors()
    row.link.refresh_from_db()
    assert row.link.display_label == approved
    main = page_of(refused)
    assert (pending in main) != (approved in main)
    assert plan.fresh(world.action).state == CapaActionState.DONE

    # A later supervisory review puts this entry back in the pending state.
    correct_review_label(editor, row, pending)
    saved = verifier.post(
        address,
        {
            **PostedControls(refused).values,
            **signing_data(world.agent, PASSWORD),
        },
    )
    if approved in main:
        assert (saved.status_code, plan.fresh(world.action).state) == (200, CapaActionState.DONE)
        assert capa_services.EVIDENCE_CHANGED in saved.context["form"].non_field_errors()
        assert plan.rev(world) == revision
    else:
        assert (saved.status_code, plan.fresh(world.action).state) == (
            302,
            CapaActionState.VERIFIED,
        )


def test_an_edit_to_a_removed_record_does_not_invalidate_current_evidence(world):
    exited = evidence.link_record(world, identifier="MAN-56", display_label="Other shift manifest")
    current = evidence.link_record(world, identifier="MAN-57", display_label="Morning manifest")
    evidence.unlink(world, exited)
    evidence.finished(world)
    verifier = signed_in_as(world.agent)
    editor = signed_in_as(world.lead)
    address = verify_address(world)
    opened = verifier.get(address)
    assert current.link.display_label in page_of(opened)
    assert exited.link.display_label not in page_of(opened)
    correct_review_label(editor, exited, "Evening manifest")
    accepted = verifier.post(
        address,
        {
            **PostedControls(opened).values,
            "result": "verified",
            "note": "Reviewed the current shipment.",
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert (
        accepted.status_code == 302 and plan.fresh(world.action).state == CapaActionState.VERIFIED
    )


@pytest.mark.parametrize(
    "timing",
    ["unchanged", "before-restore", "after-restore", "file-added-before-restore"],
)
def test_verify_after_session_expiry_checks_the_evidence_displayed_on_return(world, timing):
    original = "Day shift dispatch entry"
    correction = "Night shift dispatch entry"
    note = "Checked the corresponding handover in the dispatch register."
    row = evidence.link_record(world, display_label=original)
    evidence.finished(world)
    revision = plan.rev(world)
    verifier = browser_for(world.agent)
    editor = browser_for(world.lead)
    address = reverse("nonconformance:capa-action-verify", args=[world.capa.pk, world.action.pk])
    shown = verifier.get(address)
    assert original in page_of(shown)
    fields = PostedControls(shown).values
    end_open(world.agent)
    expired = verifier.post(
        address,
        {
            **fields,
            "result": "verified",
            "note": note,
            **signing_data(world.agent, PASSWORD),
        },
        HTTP_X_VR_FORM="true",
    )
    assert expired.status_code == 401 and expired.json()["kept"]
    draft = KeptDraft.objects.get(user=world.agent)
    assert draft.revision == revision
    assert draft.values == {"result": "verified", "note": note}
    if timing == "before-restore":
        correct_review_label(editor, row, correction)
    elif timing == "file-added-before-restore":
        upload_url = evidence.route_url(world, "add")
        upload_fields = PostedControls(editor.get(upload_url)).values
        added = editor.post(
            upload_url,
            {
                **upload_fields,
                "reason": "Preserve the supporting evidence.",
                "description": "Reviewed on the receiving bench",
                "files": [evidence.upload("dispatch-worksheet.txt")],
            },
        )
        assert added.status_code == 302

    signed_in = verifier.post(
        expired.json()["sign_in"], {"login": world.agent.username, "password": PASSWORD}
    )
    assert signed_in.status_code == 302 and signed_in.url == address
    restored = verifier.get(signed_in.url)
    assert typing.PUT_BACK in page_of(restored)
    restored_fields = PostedControls(restored).values
    assert restored_fields["expected_revision"] == fields["expected_revision"]
    assert restored_fields["note"] == note and restored_fields["result"] == "verified"
    if timing == "file-added-before-restore":
        assert "dispatch-worksheet.txt" in page_of(restored)
        assert typing.CHANGED in page_of(restored)
        refused = verifier.post(
            address,
            {
                **restored_fields,
                **signing_data(world.agent, PASSWORD),
            },
        )
        assert capa_services.STALE in refused.context["form"].non_field_errors()
        assert plan.fresh(world.action).state == CapaActionState.DONE
        assert plan.rev(world) == revision + 1
        return

    assert (correction in page_of(restored)) == (timing == "before-restore")
    assert (original in page_of(restored)) == (timing != "before-restore")
    assert (restored_fields["shown_evidence"] != fields["shown_evidence"]) == (
        timing == "before-restore"
    )
    assert plan.rev(world) == revision
    if timing == "after-restore":
        correct_review_label(editor, row, correction)
        refused = verifier.post(
            address,
            {
                **restored_fields,
                **signing_data(world.agent, PASSWORD),
            },
        )
        assert capa_services.EVIDENCE_CHANGED in refused.context["form"].non_field_errors()
        assert correction in page_of(refused) and original not in page_of(refused)
        assert plan.fresh(world.action).state == CapaActionState.DONE
        assert plan.rev(world) == revision
        corrected_fields = PostedControls(refused).values
        assert corrected_fields["shown_evidence"] != restored_fields["shown_evidence"]
        assert corrected_fields["note"] == note and corrected_fields["result"] == "verified"
        restored_fields = corrected_fields
    assert (
        verifier.post(
            address,
            {
                **restored_fields,
                **signing_data(world.agent, PASSWORD),
            },
        ).status_code
        == 302
    )
    action = plan.fresh(world.action)
    assert action.state == CapaActionState.VERIFIED and action.verification_note == note
    assert plan.rev(world) == revision + 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("edit", ["label", "system"])
@pytest.mark.parametrize("first", ["edit", "decision"])
@pytest.mark.parametrize("decision", ["verified", "not_verified"])
def test_verification_and_shared_evidence_edits_take_turns(
    client, world, lis, edit, first, decision
):
    row = evidence.link_record(world)
    evidence.finished(world)
    client.force_login(world.agent)
    url = reverse("nonconformance:capa-action-verify", args=[world.capa.pk, world.action.pk])
    drawn = client.get(url)
    assert drawn.status_code == 200
    fields = hidden(drawn)
    assert fields["shown_evidence"] == capa_services.evidence_digest(world.action)
    revision = int(fields["expected_revision"])
    new_value = "Night shift shipment" if edit == "label" else "Evening laboratory system"
    note = "Reviewed the morning handover."

    def rename():
        if edit == "label":
            return link_services.update_link(
                actor=world.tech,
                link_id=row.link_id,
                expected_revision=row.link.revision,
                display_label=new_value,
                reason="Use the new shipment label.",
            )
        return link_services.update_system(
            actor=world.admin,
            system_id=lis.pk,
            expected_revision=lis.revision,
            name=new_value,
            reason="Use the updated name of the system.",
        )

    def verify():
        return capa_services.verify_action(
            actor=world.agent,
            capa=world.capa,
            expected_revision=revision,
            action=world.action,
            result=decision,
            note=note,
            shown_evidence=fields["shown_evidence"],
        )

    event = AuditEvent.objects.filter(
        action=f"capa_action.{decision}", object_id=str(world.action.pk)
    )
    if first == "edit":
        outcome = _while_first_is_uncommitted(rename, verify)
        assert isinstance(outcome, ValidationError)
        assert outcome.messages == [capa_services.EVIDENCE_CHANGED]
        assert plan.fresh(world.action).state == CapaActionState.DONE
        assert not event.exists()
        assert plan.rev(world) == revision
    else:
        changed = _while_first_is_uncommitted(verify, rename)
        assert not isinstance(changed, ValidationError)
        action = plan.fresh(world.action)
        if decision == "verified":
            assert action.state == CapaActionState.VERIFIED
            assert (action.verified_by_id, action.verification_note) == (world.agent.pk, note)
        else:
            assert action.state == CapaActionState.OPEN
            assert (action.returned_by_id, action.return_reason) == (world.agent.pk, note)
        assert event.count() == 1
        assert plan.rev(world) == revision + 1
    updated = plan.fresh(row.link).display_label if edit == "label" else plan.fresh(lis).name
    assert updated == new_value
    assert capa_services.evidence_digest(world.action) != fields["shown_evidence"]
