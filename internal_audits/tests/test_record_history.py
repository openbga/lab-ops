"""The history shown and exported for an audit has the audit reader's scope."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.urls import reverse

from attachments.inspection import inspect_bytes
from core import history
from core.audit import record_event
from core.models import AuditEvent, ChangeReason, LabModule, RecordRevision, SignOff
from internal_audits import programme_services, services
from internal_audits.models import AuditSettings
from internal_audits.tests.conftest import PASSWORD, fresh, go
from internal_audits.tests.test_pages import form_inputs, record, url
from internal_audits.tests.test_programme_services import add, approve, edit, write
from internal_audits.tests.test_review_programme_round2_approval import signature
from teams.models import TeamMembership
from tests.signing_helpers import history_fields, signing_data

pytestmark = pytest.mark.django_db


def test_checklist_changes_compare_and_failed_writes_leave_no_revision(running, sup, monkeypatch):
    original = running.revision
    with pytest.raises(ValidationError, match="reason"):
        go(services.add_questions, sup, running, questions="Checked?", reason="  ")
    assert not running.questions.exists() and fresh(running).revision == original
    reason = ChangeReason.objects.create(text="Cover the additional shift.")
    (question,) = go(services.add_questions, sup, running, questions="Checked?", reason=reason)
    go(
        services.update_question,
        sup,
        running,
        question=question,
        text="Cold room checked?",
        reason="Name the area.",
    )
    seen = history.read_history(sup, "audit", running.pk)
    assert not seen.incomplete
    first, second = seen.revisions[-2:]
    assert first.reason == reason.text
    assert AuditEvent.objects.get(pk=first.event_ids[0]).reason == first.reason
    assert second.reason == "Name the area."
    change = history.Change("Question 1 · Question", "Checked?", "Cold room checked?")
    assert second.changes == (change,)
    assert change in seen.compare(first.number, second.number)

    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="event"):
        go(services.remove_question, sup, running, question=question, reason="Duplicate.")
    assert fresh(question).removed_at is None
    assert history.read_history(sup, "audit", running.pk).boundary == seen.boundary


def test_history_hides_an_inaccessible_ticket_even_after_removal(
    client, running, sup, tech, make_ticket, lis
):
    secret = make_ticket(restricted=True)
    ticket = go(
        services.add_examined,
        sup,
        running,
        kind="ticket",
        number=secret.number,
        reason="Private addition.",
        note="Restricted note.",
    )
    go(services.remove_examined, sup, running, examined=ticket, reason="Private correction.")
    go(
        services.link_examined_record,
        sup,
        running,
        system=lis,
        record_type="order",
        identifier="SYN-ORDER-901",
        note="External note.",
        reason="Review receipt.",
    )
    go(
        services.add_files,
        sup,
        running,
        files=[inspect_bytes("synthetic-file.txt", b"log entry")],
        description="Inspection photo.",
        reason="Keep evidence.",
    )

    privileged = history.read_history(sup, "audit", running.pk)
    assert secret.number in str(privileged.current)
    assert "Private correction." in str(privileged.entries)
    visible = history.read_history(tech, "audit", running.pk)
    assert len(visible.entries) == len(privileged.entries) - 2
    assert visible.boundary != privileged.boundary
    client.force_login(tech)
    comparison = visible.compare(visible.revisions[0].number, visible.revisions[-1].number)
    outputs = [str(visible)]
    for route in ("csv", "print"):
        response = client.post(reverse(f"record_history:{route}", args=["audit", running.pk]))
        assert response.status_code == 200
        outputs.append(b"".join(response.streaming_content).decode())
    for output in outputs:
        assert "Keep evidence." in output
    for output in [*outputs, str(comparison)]:
        for restricted in (
            secret.number,
            "Private addition.",
            "Private correction.",
            "Restricted note.",
            "SYN-ORDER-901",
            "External note.",
            "synthetic-file.txt",
            "Inspection photo.",
            "log entry",
        ):
            assert restricted not in output
    assert AuditEvent.objects.filter(action="record_history.exported", actor=tech).count() == 2
    assert history.read_history(tech, "audit", running.pk).boundary == visible.boundary


def test_a_finding_and_its_new_capa_share_a_transaction(running, sup):
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="", other_classes="Observation"
    )
    finding = record(running, sup)
    with pytest.raises(ValidationError, match="reason"):
        go(services.open_capa, sup, running, finding=finding, title="Review logs", problem="Gap")
    assert not finding.links.exists() and not RecordRevision.objects.filter(family="capa").exists()
    capa = go(
        services.open_capa,
        sup,
        running,
        finding=finding,
        title="Review logs",
        problem="Gap",
        reason="Prevent another gap.",
    )
    assert history.read_history(sup, "capa", capa.pk).revisions
    audit = history.read_history(sup, "audit", running.pk)
    assert audit.revisions[-1].reason == "Prevent another gap."
    assert any(c.after == capa.number for c in audit.revisions[-1].changes)
    go(services.unlink_record, sup, running, link=finding.links.get(), reason="Duplicate record.")
    assert any(
        c.after == "Duplicate record."
        for c in history.read_history(sup, "audit", running.pk).revisions[-1].changes
    )


def test_settings_and_programme_history_obey_role_and_module(modules_on, sup, tech, portal):
    settings = services.save_settings(
        actor=sup, expected_revision=0, action_classes="", other_classes="Observation"
    )
    with pytest.raises(ValidationError, match="reason"):
        services.save_settings(
            actor=sup, expected_revision=1, action_classes="Major", other_classes=""
        )
    assert fresh(settings).revision == 1
    services.save_settings(
        actor=sup,
        expected_revision=1,
        action_classes="Major",
        other_classes="",
        reason="Retire the old classes.",
    )
    programme = write(sup)
    item = add(programme, sup)
    approve(programme, sup)
    edit(programme, sup, item, area="Dispatch", change_reason="Change the scope.")
    changes = history.read_history(tech, "programme", programme.pk)
    assert changes.signed_boundary.kind == "audit_programme"
    assert [entry.reason for entry in changes.since] == ["Change the scope."]
    assert history.Change("Item 1 · Area", "Receiving", "Dispatch") in changes.since[0].changes
    classes = history.read_history(tech, "audit-settings", settings.pk)
    assert any(c.before == "Observation" and c.after == "" for c in classes.revisions[-1].changes)
    for family, pk in (("programme", programme.pk), ("audit-settings", settings.pk)):
        with pytest.raises(PermissionDenied):
            history.read_history(portal, family, pk)
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    with pytest.raises(Http404):
        history.read_history(tech, "programme", programme.pk)
    with pytest.raises(Http404):
        history.read_history(tech, "audit-settings", settings.pk)


def test_older_classes_use_only_the_recorded_values_and_new_edits_are_indexed(modules_on, sup):
    settings = AuditSettings.objects.create(pk=1, other_classes=["Current"])
    record_event(
        actor=sup,
        obj=settings,
        action="internal_audit.classes_saved",
        before={"other_classes": ["Previous"]},
        after={"other_classes": ["Earlier"], "extra": "Hidden"},
    )
    services.save_settings(
        actor=sup,
        expected_revision=1,
        action_classes="Major",
        other_classes="",
        reason="Align the lists.",
    )
    seen = history.read_history(sup, "audit-settings", settings.pk)
    older, edit_entry = seen.entries
    assert seen.incomplete and older.partial and older.number is None
    assert older.changes == (history.Change("Classes that need none", "Previous", "Earlier"),)
    assert history.Change("Classes that need none", "Current", "") in edit_entry.changes
    assert "Hidden" not in str(seen)


def test_approval_history_and_acknowledgement_preview(client, running, sup, sup2, manager):
    go(
        services.prepare_report,
        sup,
        running,
        summary="Inspection complete.",
        reason="All checks complete.",
    )
    client.force_login(sup2)
    address = url("report", running.pk)
    page = client.get(address)
    form = page.context["form"]
    assert form.signing_history.since[-1].reason == "All checks complete."
    data = {
        **form.initial,
        **signing_data(sup2, PASSWORD),
        **history_fields(sup2, "audit", running.pk),
    }
    for changes in ({"history_boundary": "outdated"}, {"reason": " "}):
        refused = client.post(address, {**data, **changes})
        assert refused.status_code == 200 and not SignOff.objects.exists()
    # An older writer can leave a new event without changing the audit's revision.
    # A matching report digest alone must not authorize the stale preview.
    record_event(
        actor=sup,
        obj=running,
        action="internal_audit.question_answered",
        after={"answer": "conforming"},
        reason="Confirm the handover.",
    )
    refused = client.post(address, data)
    assert refused.status_code == 200 and not SignOff.objects.exists()
    assert "Confirm the handover." in refused.text
    assert refused.context["form"].has_error("history_boundary")
    data.update(form_inputs(client.get(address)))
    assert client.post(address, data).status_code == 302
    client.force_login(manager)
    page = client.get(url("acknowledge", running.pk))
    shown = page.context["form"].signing_history
    assert shown.signed_boundary.kind == "audit_report"
    assert not shown.since
    # The acknowledgement also closes this audit in one attributed revision.
    go(services.acknowledge, manager, running, reason="Reviewed the evidence.")
    completed = history.read_history(sup, "audit", running.pk)
    assert len(completed.signatures) == 2
    assert len(completed.revisions[-1].event_ids) == 2
    assert history.Change("Status", "Reported", "Closed") in completed.revisions[-1].changes
    assert completed.signed_boundary.kind == "audit_acknowledgement"


def test_membership_change_requires_a_fresh_statement(client, planned_audit, aud, team):
    client.force_login(aud)
    address = url("statement", planned_audit.pk)
    before = form_inputs(client.get(address))
    TeamMembership.objects.create(team=team, user=aud)
    refused = client.post(address, before)
    assert refused.status_code == 200
    assert "Reopen the statement" in str(refused.context["form"].errors)
    assert not services.auditor_row(aud, planned_audit).stated_at
    updated = client.get(address)
    assert updated.context["form"]["reason"].label == "Why you audit it all the same"
    reason = "I check the other shift's work."
    assert client.post(address, {**form_inputs(updated), "reason": reason}).status_code == 302
    assert services.auditor_row(aud, planned_audit).statement_reason == reason
    assert history.read_history(aud, "audit", planned_audit.pk).revisions[-1].reason == reason


def test_programme_addition_uses_the_frequency_reason_and_edits_need_their_own(
    client, modules_on, sup
):
    programme = write(sup)
    client.force_login(sup)
    suggested = ChangeReason.objects.create(text="Increased activity on the second shift.")
    address = url("programme-item-add", programme.pk)
    response = client.get(address)
    assert suggested.text in response.text
    fields = {
        **form_inputs(response),
        "area": "Receiving",
        "audits_due": 2,
        "reason": suggested.text,
    }
    assert client.post(address, fields).status_code == 302
    assert (
        history.read_history(sup, "programme", programme.pk).revisions[-1].reason == suggested.text
    )
    item = programme.items.get()
    address = url("programme-item-edit", programme.pk, item.pk)
    form = client.get(address)
    refused = client.post(
        address, {**fields, **form_inputs(form), "area": "Dispatch", "change_reason": ""}
    )
    assert refused.context["form"].has_error("change_reason", "required")
    assert fresh(item).area == "Receiving"


def test_unlinked_signature_cannot_certify_a_programme_export(client, modules_on, sup, tech):
    programme = write(sup)
    add(programme, sup)
    signature(programme, sup, programme_services.approval_facts(fresh(programme)))
    seen = history.read_history(tech, "programme", programme.pk)
    assert len(seen.signatures) == 1 and not seen.signatures[0].intact
    client.force_login(tech)
    for route in ("csv", "print"):
        response = client.post(reverse(f"record_history:{route}", args=["programme", programme.pk]))
        assert response.status_code == 302
    assert not AuditEvent.objects.filter(action="record_history.exported").exists()
