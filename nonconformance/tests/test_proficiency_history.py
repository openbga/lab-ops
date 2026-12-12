"""Proficiency testing evidence remains readable after attributed corrections."""

import csv
from io import StringIO

import pytest
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core import history, signoffs
from nonconformance import proficiency, proficiency_signing
from nonconformance.models import Severity

pytestmark = pytest.mark.django_db
FAMILY = "proficiency"
SUBMISSION_REASON = "Checked the event against the program confirmation."
DIRECTOR_REASON = "Reviewed the analyst's attestation against the event."
CORRECTION_REASON = "The program supplied a corrected event reference."


@pytest.fixture
def event(module_on, lead, lead2, tech):
    return proficiency.create_event(
        actor=lead,
        program="Example program review",
        reference="SPR-01",
        due_on=timezone.localdate(),
        laboratory=None,
        analyst=tech,
        director=lead2,
    )


@pytest.fixture
def signed_event(event, lead2, tech):
    event = proficiency_signing.sign_analyst(
        actor=tech,
        event=event,
        expected_revision=event.revision,
        shown_digest=proficiency_signing.preview(event, tech)["digest"],
        proof=None,
        reason=SUBMISSION_REASON,
    )
    return proficiency_signing.sign_director(
        actor=lead2,
        event=event,
        expected_revision=event.revision,
        shown_digest=proficiency_signing.preview(event, lead2)["digest"],
        proof=None,
        reason=DIRECTOR_REASON,
    )


def test_history_checks_the_module_and_current_staff_access(
    client, event, module_on, agent, portal
):
    report = history.read_history(agent, FAMILY, event.pk)
    assert report.title == event.number
    assert report.url == reverse("nonconformance:proficiency-detail", args=[event.pk])
    assert history.owner_module(FAMILY) == "nonconformance"
    with pytest.raises(PermissionDenied):
        history.read_history(portal, FAMILY, event.pk)

    User.objects.filter(pk=agent.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        history.read_history(agent, FAMILY, event.pk)
    User.objects.filter(pk=agent.pk).update(is_active=True)
    agent.groups.clear()
    with pytest.raises(PermissionDenied):
        history.read_history(agent, FAMILY, event.pk)

    client.force_login(event.analyst)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    with pytest.raises(Http404):
        history.read_history(event.analyst, FAMILY, event.pk)
    assert client.get(reverse("record_history:detail", args=(FAMILY, event.pk))).status_code == 404
    assert client.post(reverse("record_history:csv", args=(FAMILY, event.pk))).status_code == 404


def test_signed_revisions_and_export_retain_evidence_after_detail_correction(
    client, signed_event, agent, lead, lead2, tech
):
    report = history.read_history(agent, FAMILY, signed_event.pk)
    assert not report.incomplete and not report.missing_signature
    assert [entry.number for entry in report.revisions] == [1, 2, 3]
    _, attestation, review = report.revisions
    assert (attestation.actor, attestation.reason) == (tech.username, SUBMISSION_REASON)
    assert (review.actor, review.reason) == (lead2.username, DIRECTOR_REASON)
    [analyst_receipt] = attestation.signatures
    [director_receipt] = review.signatures
    assert (analyst_receipt.id, director_receipt.id) == (
        signed_event.analyst_sign_off_id,
        signed_event.director_sign_off_id,
    )
    assert analyst_receipt.intact and director_receipt.intact
    assert report.signed_boundary == director_receipt
    assert not report.since
    contents = [signed_event.analyst_sign_off.content, signed_event.director_sign_off.content]

    corrected = proficiency.update_event(
        actor=lead,
        event=signed_event,
        expected_revision=signed_event.revision,
        program=signed_event.program,
        reference="SPR-02",
        due_on=signed_event.due_on,
        laboratory=None,
        analyst=tech,
        director=lead2,
        reason=CORRECTION_REASON,
    )

    updated = history.read_history(agent, FAMILY, corrected.pk)
    assert not updated.incomplete and not updated.missing_signature
    assert updated.boundary != report.boundary
    assert updated.signatures == report.signatures
    assert updated.signed_boundary == director_receipt
    [edit] = updated.since
    assert (edit.number, edit.actor, edit.reason) == (4, lead.username, CORRECTION_REASON)
    assert not edit.signatures
    changes = {item.field: (item.before, item.after) for item in edit.changes}
    assert changes["External reference"] == ("SPR-01", "SPR-02")
    assert changes["Analyst signature ID"] == (str(analyst_receipt.id), "")
    assert changes["Director signature ID"] == (str(director_receipt.id), "")
    assert (
        list(
            signoffs.for_record(corrected._meta.label_lower, corrected.pk).values_list(
                "content", flat=True
            )
        )
        == contents
    )

    client.force_login(agent)
    response = client.post(reverse("record_history:csv", args=(FAMILY, corrected.pk)))
    assert response.status_code == 200
    exported = csv.DictReader(StringIO(b"".join(response.streaming_content).decode("utf-8-sig")))
    assert [
        (row["Revision"], row["Signature ID"], row["Signature verification"])
        for row in exported
        if row["Row type"] == "Signature"
    ] == [("2", str(analyst_receipt.id), "Verified"), ("3", str(director_receipt.id), "Verified")]
    assert history.read_history(agent, FAMILY, corrected.pk).boundary == updated.boundary


def test_history_keeps_supplied_score_outcomes_and_original_nonconformance(
    signed_event, agent, lead
):
    event = proficiency.evaluate(
        actor=lead,
        event=signed_event,
        expected_revision=signed_event.revision,
        score="17.00 points",
        acceptable=False,
        evaluation="Recorded the initial program decision.",
        severity=Severity.MAJOR,
    )
    reason = "The program replaced its initial decision."
    corrected = proficiency.evaluate(
        actor=lead,
        event=event,
        expected_revision=event.revision,
        score="19.50 points",
        acceptable=True,
        evaluation="Recorded the revised program decision.",
        reason=reason,
    )

    report = history.read_history(agent, FAMILY, corrected.pk)
    assert not report.incomplete
    first, second = report.since
    assert second.reason == reason
    compared = {
        item.field: (item.before, item.after)
        for item in report.compare(first.number, second.number)
    }
    assert compared["Outcome"] == ("Unacceptable", "Acceptable")
    assert compared["Score (supplied)"] == ("17.00 points", "19.50 points")
    number = event.nonconformance.number
    assert compared["Nonconformance"] == (number, number)
    assert compared["Evaluation"] == (
        "Recorded the initial program decision.",
        "Recorded the revised program decision.",
    )
