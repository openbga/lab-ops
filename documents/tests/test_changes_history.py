"""Review, comparison and export use the same change and training permissions."""

import pytest
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.urls import reverse

from core import history
from core.models import LabModule
from documents.changes import selectors, services, signing
from documents.services import laboratory_today
from training import services as training
from training.models import TrainingType

pytestmark = pytest.mark.django_db
FAMILY = "change_control"


@pytest.fixture
def proposal(module_on, admin):
    return {
        "title": "Callback hours",
        "description": "Offer an earlier callback window.",
        "rationale": "Support morning enquiries.",
        "impact": "The desk team will cover early calls.",
        "approver": admin,
        "effective_on": laboratory_today(),
    }


def _approve(draft, admin):
    return signing.approve(
        actor=admin,
        change=draft,
        expected_revision=draft.revision,
        shown_digest=signing.preview(draft, admin)["digest"],
        reason="The proposed rota covers the new hours.",
        proof=None,
    )


def test_history_checks_current_account_and_module(
    client, module_on, lead, admin, tech, portal, proposal
):
    change = services.create(actor=lead, **proposal)
    page = reverse("record_history:detail", args=(FAMILY, change.pk))
    download = reverse("record_history:csv", args=(FAMILY, change.pk))
    assert history.owner_module(FAMILY) == "documents"
    assert history.read_history(admin, FAMILY, change.pk).url == reverse(
        "documents:changes:detail", args=[change.pk]
    )
    lead.groups.clear()
    for user in (lead, tech, portal):
        with pytest.raises(PermissionDenied):
            history.read_history(user, FAMILY, change.pk)
    client.force_login(tech)
    assert client.get(page).status_code == 403
    assert client.post(download).status_code == 403
    client.force_login(admin)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    with pytest.raises(Http404):
        history.read_history(admin, FAMILY, change.pk)
    assert client.get(page).status_code == 404
    assert client.post(download).status_code == 404


def test_withdrawal_keeps_the_signed_revision_and_earlier_plan(client, lead, admin, proposal):
    change = services.create(actor=lead, **proposal)
    before = history.read_history(admin, FAMILY, change.pk)
    corrected = services.edit(
        actor=lead,
        change=change,
        expected_revision=change.revision,
        reason="Identify the affected team.",
        **(proposal | {"title": "Dispatch callback hours"}),
    )
    shown = history.read_history(admin, FAMILY, change.pk)
    assert before.boundary != shown.boundary and len(shown.since) == 2
    approved = _approve(corrected, admin)
    withdrawn = services.withdraw(
        actor=lead,
        change=approved,
        expected_revision=approved.revision,
        reason="The early shift is no longer needed.",
    )
    report = history.read_history(lead, FAMILY, withdrawn.pk)
    assert not report.incomplete and not report.missing_signature
    _, correction, approval, withdrawal = report.revisions
    assert correction.reason == "Identify the affected team."
    assert (approval.actor, approval.reason) == (
        admin.username,
        "The proposed rota covers the new hours.",
    )
    assert approval.signatures == report.signatures == (report.signed_boundary,)
    assert report.signed_boundary.intact and report.signed_boundary.id == approved.approval_id
    assert report.since == (withdrawal,)
    assert withdrawal.reason == "The early shift is no longer needed."
    changes = {item.field: (item.before, item.after) for item in report.compare(1, 4)}
    assert changes["Title"] == ("Callback hours", "Dispatch callback hours")
    assert changes["Status"] == ("Draft", "Withdrawn")
    client.force_login(lead)
    response = client.post(reverse("record_history:csv", args=(FAMILY, withdrawn.pk)))
    exported = b"".join(response.streaming_content).decode()
    assert "change_approval" in exported and approved.approval.checksum in exported
    assert "Verified" in exported and withdrawal.reason in exported
    assert history.read_history(lead, FAMILY, withdrawn.pk).boundary == report.boundary


def test_training_evidence_depends_on_current_switch_across_history_and_exports(
    client, lead, admin, tech, proposal
):
    switch = LabModule.objects.create(key="training", is_enabled=True)
    topic = "Callback coverage"
    change = services.create(actor=lead, training_topics=[topic], **proposal)
    approved = _approve(change, admin)
    session = training.create_record(
        actor=lead,
        attendees=[tech],
        topic=topic,
        kind=TrainingType.GENERAL,
        method="Briefing",
        trainer="Rota coordinator",
        completed_on=laboratory_today(),
    )
    closed = services.close(
        actor=lead,
        change=approved,
        expected_revision=approved.revision,
        versions={},
        training={selectors.current_plan(approved).training.get().pk: session.pk},
        completion_note="The team has practised the new callback schedule.",
    )
    assert signing.intact(closed)
    client.force_login(admin)
    label = f"Training record {session.record_id}, revision {session.number}"
    for enabled in (True, False):
        switch.is_enabled = enabled
        switch.save(update_fields=["is_enabled"])
        report = history.read_history(admin, FAMILY, closed.pk)
        assert not report.incomplete and report.signed_boundary.intact
        for text in (str(report.current), str(report.entries), str(report.compare(1, 3))):
            assert topic in text
            assert ("Training evidence" in text) == enabled
            assert (label in text) == enabled
        for route in ("csv", "print"):
            response = client.post(reverse(f"record_history:{route}", args=(FAMILY, closed.pk)))
            exported = b"".join(response.streaming_content).decode()
            assert topic in exported
            assert ("Training evidence" in exported) == enabled
            assert (label in exported) == enabled


def test_unverified_signature_prevents_export(client, lead, admin, proposal, monkeypatch):
    approved = _approve(services.create(actor=lead, **proposal), admin)
    original = signing._facts

    def different_plan(change, plan):
        return original(change, plan) | {"impact": "A different plan"}

    monkeypatch.setattr(signing, "_facts", different_plan)
    report = history.read_history(lead, FAMILY, approved.pk)
    assert not report.signatures[0].intact and not report.signed_boundary
    client.force_login(lead)
    response = client.post(reverse("record_history:csv", args=(FAMILY, approved.pk)))
    assert response.status_code == 302
    assert response.url == reverse("record_history:detail", args=(FAMILY, approved.pk))
