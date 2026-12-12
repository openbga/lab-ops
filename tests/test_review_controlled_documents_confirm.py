"""Confirmation of the controlled-document redraw and display changes on synthetic records."""

from contextlib import contextmanager

import pytest
from django.db import OperationalError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from core import modules
from core import signing as signing_service
from core.management.commands import seed_demo
from core.models import AuditEvent, SignOff
from documents import services, views
from documents.tests import test_flow as record_examples
from documents.tests.conftest import signed_submission
from teams import services as team_services
from tests import test_review_controlled_documents as originals
from tests import test_review_controlled_documents_verify as verification

admin = originals.admin
at_stage = originals.at_stage
director = originals.director
lead = originals.lead
make_user = originals.make_user
module_on = originals.module_on
pdf = originals.pdf
plain_static_storage = originals.plain_static_storage
quick_password_hasher = originals.quick_password_hasher
team = originals.team
tech = originals.tech

document_url = originals.document_url
form_revision = originals.form_revision
review_session = originals.review_session
form_body = verification.form_body


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("action", "stage", "missing_field"),
    [
        ("edit", "empty", "title"),
        ("retire", "empty", "reason"),
        ("version-add", "empty", "change_summary"),
        ("version-withdraw", "draft", "reason"),
        ("version-schedule", "approved", "effective_from"),
        ("version-approve", "in_review", "confirm_password"),
    ],
)
def test_change_after_field_validation_gives_one_warning_and_keeps_the_new_revision(
    action, stage, missing_field, at_stage, lead, director, admin, team, pdf, monkeypatch
):
    document, version = at_stage(stage, signer=director)
    session = review_session(director if action == "version-approve" else lead)
    editor = review_session(admin)
    address = document_url(action, document, version)
    opened = session.get(address)
    sent = form_revision(opened)
    edit = document_url("edit", document)
    other_revision = form_revision(editor.get(edit))
    data = (
        signed_submission(opened, reason="Reviewed the document and its current version.")
        if action == "version-approve"
        else verification.action_data(action, sent, team, pdf)
    )
    del data[missing_field]
    real_reading = views.one_reading

    def change_title():
        result = editor.post(
            edit,
            {
                "reason": "Clarify the details of the document.",
                "title": "Revised storage register",
                "owner_team": team.pk,
                "expected_revision": other_revision,
            },
        )
        assert result.status_code == 302

    @contextmanager
    def commit_before_reading():
        verification.on_another_connection(change_title)
        with real_reading():
            yield

    with monkeypatch.context() as patch:
        patch.setattr(views, "one_reading", commit_before_reading)
        refused = session.post(address, data)

    body = form_body(refused)
    assert "Revised storage register" in body
    assert missing_field in refused.context["form"].errors
    assert list(refused.context["form"].non_field_errors()).count(services.STALE) == 1
    assert form_revision(refused) == sent + 1 == originals.revision_of(document)
    assert 'type="submit"' in body


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("action", "stage", "other_action", "reason"),
    [
        ("version-submit", "draft", "version-submit", "Only a draft is sent for approval."),
        (
            "version-approve",
            "in_review",
            "version-withdraw",
            "Only a version in review is approved.",
        ),
        (
            "version-schedule",
            "approved",
            "version-schedule",
            "Only an approved version without an effective date takes one.",
        ),
        (
            "version-withdraw",
            "approved",
            "version-schedule",
            "A version with an effective date is not withdrawn.",
        ),
        ("version-withdraw", "draft", "version-withdraw", "This version is already withdrawn."),
    ],
)
def test_unavailable_version_step_explains_itself_once_and_leaves_cancel(
    action, stage, other_action, reason, at_stage, lead, director, admin, team, pdf
):
    document, version = at_stage(stage, signer=director)
    session = review_session(director if action == "version-approve" else lead)
    manager = review_session(admin)
    address = document_url(action, document, version)
    opened = session.get(address)
    old = form_revision(opened)
    other = document_url(other_action, document, version)
    second = manager.post(
        other, verification.action_data(other_action, form_revision(manager.get(other)), team, pdf)
    )
    assert second.status_code == 302
    before = verification.doc_state(document)
    data = (
        signed_submission(opened, reason="Reviewed the document and its current version.")
        if action == "version-approve"
        else verification.action_data(action, old, team, pdf)
    )
    refused = session.post(address, data)
    refused_form = form_body(refused)
    assert list(refused.context["form"].non_field_errors()).count(reason) == 1
    assert reason in refused_form and 'type="submit"' not in refused_form
    assert "Cancel" in refused_form
    assert form_revision(refused) == old + 1
    assert verification.doc_state(document) == before


@pytest.mark.django_db
def test_supervisor_can_still_withdraw_after_reading_the_new_approval(
    at_stage, lead, director, team, pdf
):
    document, version = at_stage("in_review")
    manager, signer = review_session(lead), review_session(director)
    withdraw = document_url("version-withdraw", document, version)
    drawn = form_revision(manager.get(withdraw))
    approval = document_url("version-approve", document, version)
    signed = signer.post(
        approval,
        signed_submission(
            signer.get(approval), reason="Reviewed the document and its current version."
        ),
    )
    assert signed.status_code == 302
    data = verification.action_data("version-withdraw", drawn, team, pdf)
    refused = manager.post(withdraw, data)
    body = form_body(refused)
    assert "Approved" in body and "changed after you opened" in body
    assert 'type="submit"' in body and data["reason"] in body
    data["expected_revision"] = form_revision(refused)
    assert manager.post(withdraw, data).status_code == 302
    version.refresh_from_db()
    assert version.state == "withdrawn" and version.approval_id


@pytest.mark.django_db(transaction=True)
def test_withdrawal_during_signing_shows_the_state_refusal_after_a_real_password_check(
    at_stage, director, lead, monkeypatch
):
    document, version = at_stage("in_review")
    signing, managing = review_session(director), review_session(lead)
    approve = document_url("version-approve", document, version)
    drawer = signing.get(approve)
    withdraw = document_url("version-withdraw", document, version)
    other_revision = form_revision(managing.get(withdraw))
    real_check = signing_service.check_factors
    calls = []

    def withdraw_version():
        response = managing.post(
            withdraw, {"expected_revision": other_revision, "reason": "Sample revision recalled."}
        )
        assert response.status_code == 302

    def check_while_withdrawing(request, **details):
        result = real_check(request, **details)
        verification.on_another_connection(withdraw_version)
        calls.append(result[1])
        return result

    monkeypatch.setattr(signing_service, "check_factors", check_while_withdrawing)
    refused = signing.post(
        approve, signed_submission(drawer, reason="Reviewed the document and its current version.")
    )
    assert len(calls) == 1 and not calls[0]
    body = form_body(refused)
    reason = "Only a version in review is approved."
    assert reason in body and 'type="submit"' not in body
    version.refresh_from_db()
    assert version.state == "withdrawn" and not SignOff.objects.exists()
    guide = drawer.context["page_documentation"]
    rule = next(
        item["description"]
        for section in guide["sections"]
        for item in section.get("items", [])
        if item["label"] == reason
    )
    assert "Your password is not checked for it." not in rule


@pytest.mark.django_db(transaction=True)
def test_a_transfer_records_team_names_that_existed_together(
    client, monkeypatch, module_on, admin, lead, team
):
    document = record_examples.new_document(lead, team)
    receiving = team_services.create_team(actor=admin, name="Sample receipt")
    initial_names = (team.name, receiving.name)
    revised_names = ("Analytical services", "Specimen intake")

    def rename_teams():
        # Both names change in one commit, so there are only two possible pairs.
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '2s'")
            for group, name in zip((team, receiving), revised_names, strict=True):
                team_services.update_team(
                    actor=admin,
                    team_id=group.pk,
                    expected_revision=group.revision,
                    name=name,
                    reason="Rename the sections.",
                )

    def rename_if_free():
        try:
            rename_teams()
        except OperationalError as error:
            if getattr(error.__cause__, "sqlstate", None) != "55P03":
                raise
            return False
        return True

    original_lookup = services._team
    renamed = False

    def lookup_with_concurrent_rename(owner):
        nonlocal renamed
        found = original_lookup(owner)
        renamed = verification.on_another_connection(rename_if_free)
        return found

    monkeypatch.setattr(services, "_team", lookup_with_concurrent_rename)
    updated, changed = services.edit_document(
        actor=lead,
        document=document,
        title=document.title,
        owner_team=receiving,
        expected_revision=document.revision,
        reason="Correct the details of the synthetic document.",
    )
    assert changed and updated.owner_team_id == receiving.pk
    # This also permits an implementation that holds the names through the transfer.
    if not renamed:
        rename_teams()
    event = AuditEvent.objects.get(
        action="document.edited", object_type="documents.document", object_id=str(document.pk)
    )
    assert (event.before["owner_team"], event.after["owner_team"]) == (team.pk, receiving.pk)
    recorded = (event.before["owner_team_name"], event.after["owner_team_name"])
    client.force_login(lead)
    response = client.get(reverse("documents:detail", args=[document.pk]))
    assert response.status_code == 200
    (edit,) = [item for item in response.context["history"] if item["title"] == "Details edited"]
    assert edit["changes"] == [("Owner team", *recorded)]
    assert recorded in (initial_names, revised_names)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "incomplete_content",
    ["", "null", "[]", '{"record": {}}', '{"record": {"document": []}}'],
)
def test_unreadable_signed_title_draws_the_warning_on_the_approval_and_its_table_row(
    client, monkeypatch, module_on, lead, director, team, pdf, incomplete_content
):
    document = record_examples.new_document(lead, team)
    version = record_examples.approved(lead, director, document, pdf)
    load_record = SignOff.from_db

    def incomplete_read(cls, db, field_names, values):
        item = load_record(db, field_names, values)
        if item.pk == version.approval_id:
            item.content = incomplete_content
        return item

    # Model the incomplete read while leaving the stored record and checksum intact.
    monkeypatch.setattr(SignOff, "from_db", classmethod(incomplete_read))
    client.force_login(lead)
    response = client.get(reverse("documents:detail", args=[document.pk]))
    assert response.status_code == 200
    for heading in ("on-way-heading", "versions-heading"):
        text = verification.record_visible_text(verification.record_panel(response, heading))
        assert "Does not match what was signed" in text
        assert "Signed as" not in text


@pytest.mark.django_db
def test_archive_only_list_distinguishes_current_all_filtered_and_invalid(
    client, module_on, lead, tech, team
):
    document = record_examples.new_document(lead, team, "ARCHIVE-12")
    services.retire_document(
        actor=lead,
        document=document,
        expected_revision=document.revision,
        retired_on=timezone.localdate(),
        reason="End of use.",
    )
    client.force_login(tech)
    listing = reverse("documents:list")

    def empty_notice(response):
        assert response.status_code == 200
        assert not list(response.context["page_obj"])
        assert b'class="vr-table-footer vr-pagination"' not in response.content
        return response.content.split(b'<div class="vr-empty"', 1)[1].split(b"</div>", 1)[0]

    current = empty_notice(client.get(listing))
    assert b'<p class="vr-empty-title">No documents match</p>' in current
    assert b"Show All to include retired documents" in current
    assert b">New document</a>" not in current
    active_search = empty_notice(client.get(listing, {"show": "every", "q": "missing"}))
    assert b'data-kind="no-results"' in active_search
    assert b">Clear filters</a>" in active_search
    invalid = empty_notice(client.get(listing, {"show": "unknown", "q": "archive"}))
    assert b'data-kind="error" role="alert"' in invalid
    assert b"no documents are listed until it is corrected" in invalid
    for selection in ("retired", "every"):
        matched = client.get(listing, {"show": selection})
        assert [row.pk for row in matched.context["page_obj"]] == [document.pk]
        footer = matched.content.split(b'class="vr-table-footer vr-pagination">', 1)[1]
        assert b"documents matching filters" in footer.split(b"</p>", 1)[0]


@pytest.mark.django_db(transaction=True)
def test_demo_document_summary_matches_one_switch_state_during_deactivation(
    admin, director, module_on
):
    def document_work():
        summary = seed_demo.held_reach(director)
        return summary["controlled documents"], summary["document approvals"]

    def disable_documents():
        modules.set_enabled(
            actor=admin,
            key="documents",
            enabled=False,
            expected_revision=module_on.revision,
            reason="Pause the demonstration.",
        )

    before = document_work()
    assert before == (True, frozenset({"procedure"}))
    switched = False

    def turn_off_after_switch_read(execute, sql, params, many, sql_context):
        nonlocal switched
        result = execute(sql, params, many, sql_context)
        if not switched and '"core_labmodule"' in sql and "documents" in (params or ()):
            switched = True
            verification.on_another_connection(disable_documents)
        return result

    with connection.execute_wrapper(turn_off_after_switch_read):
        reported = document_work()
    after = document_work()
    assert switched and after == (False, frozenset())
    assert reported in (before, after)
