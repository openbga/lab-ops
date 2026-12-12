"""Confirmation of the evidence the reviewer sees on a newly drawn Verify form."""

import pytest

from accounts.models import KeptDraft
from desk.tests.test_kept_typing import browser_for, end_open
from desk.tests.test_review_assignment_lock_order_verify3 import Session, paused
from links import services as link_services
from links.tests.conftest import lis as lis
from nonconformance import capa_services, capa_views
from nonconformance.models import CapaActionState
from nonconformance.tests import conftest as people
from nonconformance.tests import test_capa_evidence as evidence
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests import test_kept_typing as typing
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls
from nonconformance.tests.test_signed_closing import page_of
from tests.signing_helpers import signing_data
from tests.test_review_capa_evidence_confirm import (
    correct_review_label,
    signed_in_as,
    verify_address,
)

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


@pytest.mark.parametrize("missing", ["result", "note"])
def test_label_edited_after_a_field_error_requires_review_before_return(world, missing):
    original = "Dispatch manifest from the morning shift"
    correction = "Corrected dispatch manifest from the evening shift"
    row = evidence.link_record(world, display_label=original)
    evidence.finished(world)
    verifier = signed_in_as(world.agent)
    editor = signed_in_as(world.lead)
    address = verify_address(world)
    initial = PostedControls(verifier.get(address)).values
    reason = "The depot signature is missing."
    typed = {"result": "not_verified", "note": reason}
    incomplete = {name: value for name, value in typed.items() if name != missing}
    field_error = verifier.post(
        address,
        {
            **initial,
            **incomplete,
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert field_error.status_code == 200 and missing in field_error.context["form"].errors
    assert original in page_of(field_error)
    fields = PostedControls(field_error).values
    assert (
        fields["shown_evidence"]
        == initial["shown_evidence"]
        == (capa_services.evidence_digest(world.action))
    )

    correct_review_label(editor, row, correction)
    revision = plan.rev(world)
    refused = verifier.post(
        address,
        {
            **fields,
            missing: typed[missing],
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert refused.status_code == 200
    assert capa_services.EVIDENCE_CHANGED in refused.context["form"].non_field_errors()
    assert correction in page_of(refused) and original not in page_of(refused)
    assert plan.fresh(world.action).state == CapaActionState.DONE and plan.rev(world) == revision
    reviewed = PostedControls(refused).values
    assert reviewed["shown_evidence"] != fields["shown_evidence"]
    assert reviewed["result"] == typed["result"] and reviewed["note"] == reason
    assert (
        verifier.post(
            address,
            {
                **reviewed,
                **signing_data(world.agent, PASSWORD),
            },
        ).status_code
        == 302
    )
    returned = plan.fresh(world.action)
    assert returned.state == CapaActionState.OPEN and returned.return_reason == reason
    assert returned.returned_by_id == world.agent.pk and plan.rev(world) == revision + 1


@pytest.mark.parametrize("withdraw", [False, True], ids=["label-edit", "label-edit-and-withdrawal"])
def test_session_copy_after_a_refusal_restores_the_note_and_checks_current_evidence(
    world, withdraw
):
    row = evidence.link_record(world, display_label="Draft collection receipt")
    [stored] = evidence.add_files(world)
    evidence.finished(world)
    revision = plan.rev(world)
    verifier = browser_for(world.agent)
    editor = browser_for(world.lead)
    address = verify_address(world)
    initial = PostedControls(verifier.get(address)).values
    corrected = "Collection receipt pending dispatch"
    final_label = "Final collection receipt"
    correct_review_label(editor, row, corrected)
    typed = {"result": "verified", "note": "Read the dispatch receipt."}
    refused = verifier.post(
        address,
        {
            **initial,
            **typed,
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert refused.status_code == 200 and corrected in page_of(refused)
    assert capa_services.EVIDENCE_CHANGED in refused.context["form"].non_field_errors()
    retry = PostedControls(refused).values
    assert retry["shown_evidence"] != initial["shown_evidence"]
    end_open(world.agent)
    expired = verifier.post(
        address,
        {**retry, **signing_data(world.agent, PASSWORD)},
        HTTP_X_VR_FORM="true",
    )
    assert expired.status_code == 401 and expired.json()["kept"]
    draft = KeptDraft.objects.get(user=world.agent)
    assert draft.values == typed and draft.revision == revision

    correct_review_label(editor, row, final_label)
    if withdraw:
        withdraw_url = evidence.route_url(world, "withdraw", stored=stored)
        submission = editor.post(
            withdraw_url,
            {
                **PostedControls(editor.get(withdraw_url)).values,
                "reason": "The replacement receipt is in the register.",
            },
        )
        assert submission.status_code == 302
    signed_in = verifier.post(
        expired.json()["sign_in"], {"login": world.agent.username, "password": PASSWORD}
    )
    assert signed_in.status_code == 302 and signed_in.url == address
    restored = verifier.get(signed_in.url)
    visible = page_of(restored)
    assert typing.PUT_BACK in visible and (typing.CHANGED in visible) == withdraw
    assert final_label in visible and corrected not in visible and stored.original_name in visible
    download = evidence.route_url(world, "download", stored=stored)
    assert (download in visible) == (not withdraw)
    restored_fields = PostedControls(restored).values
    assert all(restored_fields[field] == value for field, value in typed.items())
    assert int(restored_fields["expected_revision"]) == revision
    assert restored_fields["shown_evidence"] != retry["shown_evidence"]
    assert restored_fields["shown_evidence"] == capa_services.evidence_digest(world.action)
    saved = verifier.post(
        address,
        {
            **restored_fields,
            **signing_data(world.agent, PASSWORD),
        },
    )
    if withdraw:
        assert saved.status_code == 200
        assert capa_services.STALE in saved.context["form"].non_field_errors()
        assert plan.fresh(world.action).state == CapaActionState.DONE
        assert plan.rev(world) == revision + 1
        fresh_fields = PostedControls(verifier.get(address)).values
        assert fresh_fields["shown_evidence"] == restored_fields["shown_evidence"]
        assert int(fresh_fields["expected_revision"]) == revision + 1
        saved = verifier.post(
            address,
            {
                **fresh_fields,
                **typed,
                **signing_data(world.agent, PASSWORD),
            },
        )
    assert saved.status_code == 302
    action = plan.fresh(world.action)
    assert action.state == CapaActionState.VERIFIED and action.verification_note == typed["note"]


def test_drawn_rows_keep_their_checksum_after_the_live_evidence_changes(
    ctx, lis, django_assert_num_queries
):
    evidence.opened(ctx, second=True)
    first, second = evidence.add_files(
        ctx,
        files=[evidence.log_file("day-sheet.txt"), evidence.log_file("night-sheet.txt")],
    )
    evidence.withdraw(ctx, first)
    current = evidence.link_record(ctx, identifier="DOCK  19", display_label="Inbound dispatch")
    removed = evidence.link_record(ctx, identifier="DOCK 51", display_label="Superseded manifest")
    evidence.unlink(ctx, removed)
    other = evidence.link_record(
        ctx, action=ctx.second, actor=ctx.helper, identifier="DOCK 73", display_label="Other action"
    )
    evidence.finished(ctx)
    verifier = signed_in_as(ctx.agent)
    address = verify_address(ctx)
    drawn = verifier.get(address)
    fields = PostedControls(drawn).values
    files, records = drawn.context["evidence"]
    assert [item.pk for item in files] == [first.pk, second.pk]
    assert [item.is_withdrawn for item in files] == [True, False]
    assert [item.pk for item in records] == [current.pk]
    main = page_of(drawn)
    assert all(value in main for value in (first.original_name, second.original_name, "DOCK  19"))
    assert removed.link.display_label not in main and other.link.display_label not in main

    editor = signed_in_as(ctx.lead)
    correct_review_label(editor, current, "Outbound dispatch")
    evidence.withdraw(ctx, second)
    # Even after both a file and a link change, hashing the rows already rendered
    # must neither re-read the database nor pick up a newer related record.
    with django_assert_num_queries(0):
        assert capa_services.evidence_digest_of(files, records) == fields["shown_evidence"]
    fresh = verifier.get(address)
    assert "Outbound dispatch" in page_of(fresh) and "Inbound dispatch" not in page_of(fresh)
    latest = PostedControls(fresh).values
    assert latest["shown_evidence"] != fields["shown_evidence"]
    assert latest["shown_evidence"] == capa_services.evidence_digest(ctx.action)
    accepted = verifier.post(
        address,
        {
            **latest,
            "result": "verified",
            "note": "Checked the updated dispatch record.",
            **signing_data(ctx.agent, PASSWORD),
        },
    )
    assert accepted.status_code == 302 and plan.fresh(ctx.action).state == CapaActionState.VERIFIED


def test_verification_with_empty_evidence_survives_a_field_error(world):
    evidence.finished(world)
    verifier = signed_in_as(world.agent)
    address = verify_address(world)
    opened = verifier.get(address)
    assert "None yet." in page_of(opened)
    fields = PostedControls(opened).values
    refused = verifier.post(
        address,
        {
            **fields,
            "note": "Checked the completion statement.",
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert refused.status_code == 200 and "result" in refused.context["form"].errors
    assert "None yet." in page_of(refused)
    retry = PostedControls(refused).values
    assert (
        retry["shown_evidence"]
        == fields["shown_evidence"]
        == capa_services.evidence_digest(world.action)
    )
    accepted = verifier.post(
        address,
        {
            **retry,
            "result": "verified",
            **signing_data(world.agent, PASSWORD),
        },
    )
    assert accepted.status_code == 302
    assert plan.fresh(world.action).verification_note == retry["note"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("surface", ["first-get", "evidence-refusal"])
@pytest.mark.parametrize("edit_at", ["before-reading-rows", "after-reading-rows"])
@pytest.mark.parametrize("changed", ["label", "system"])
def test_verify_digest_tracks_the_rows_drawn_during_a_shared_edit(
    world, lis, surface, edit_at, changed
):
    row = evidence.link_record(world, display_label="Printed shipping checklist")
    evidence.finished(world)
    verifier = signed_in_as(world.agent)
    address = verify_address(world)
    result = "not_verified"
    note = "Please confirm the delivery on the signed checklist."
    if surface == "evidence-refusal":
        original = PostedControls(verifier.get(address)).values
        correct_review_label(signed_in_as(world.lead), row, "Shipping checklist under review")

    revision = plan.rev(world)
    old_digest = capa_services.evidence_digest(world.action)
    old_value = row.link.display_label if changed == "label" else lis.name
    new_value = "Evening shipping checklist" if changed == "label" else "Evening dispatch system"

    def edit():
        if changed == "label":
            return link_services.update_link(
                actor=world.lead,
                link_id=row.link_id,
                expected_revision=row.link.revision,
                display_label=new_value,
                reason="The second shift confirmed the label.",
            )
        return link_services.update_system(
            actor=world.admin,
            system_id=lis.pk,
            expected_revision=lis.revision,
            name=new_value,
            reason="Use the current name of the dispatch system.",
        )

    writer = Session(edit)

    def start_edit():
        # If a reader holds a lock, let it finish drawing before requiring the writer to commit.
        assert writer.start().waiting_or_ended(seconds=5) in {"ended", "waiting"}, writer.error

    with paused(capa_views, "_evidence_for", start_edit, before=edit_at == "before-reading-rows"):
        if surface == "first-get":
            response = verifier.get(address)
        else:
            response = verifier.post(
                address,
                {
                    **original,
                    "result": result,
                    "note": note,
                    **signing_data(world.agent, PASSWORD),
                },
            )
            assert capa_services.EVIDENCE_CHANGED in response.context["form"].non_field_errors()
    assert writer.join(seconds=10) == "done", writer.error

    assert response.status_code == 200
    rendered = page_of(response)
    assert (old_value in rendered) != (new_value in rendered)
    fields = PostedControls(response).values
    current_digest = capa_services.evidence_digest(world.action)
    assert current_digest != old_digest
    assert fields["shown_evidence"] == (current_digest if new_value in rendered else old_digest)
    if surface == "evidence-refusal":
        assert (fields["result"], fields["note"]) == (result, note)
    assert plan.rev(world) == revision
    saved = verifier.post(
        address,
        {
            **fields,
            "result": result,
            "note": note,
            **signing_data(world.agent, PASSWORD),
        },
    )
    if old_value in rendered:
        assert saved.status_code == 200
        assert capa_services.EVIDENCE_CHANGED in saved.context["form"].non_field_errors()
        assert (
            plan.rev(world) == revision and plan.fresh(world.action).state == CapaActionState.DONE
        )
        assert new_value in page_of(saved) and old_value not in page_of(saved)
        refreshed = PostedControls(saved).values
        assert refreshed["shown_evidence"] == current_digest
        saved = verifier.post(
            address,
            {
                **refreshed,
                **signing_data(world.agent, PASSWORD),
            },
        )
    assert saved.status_code == 302
    action = plan.fresh(world.action)
    assert (action.state, action.return_reason) == (CapaActionState.OPEN, note)
    assert plan.rev(world) == revision + 1
