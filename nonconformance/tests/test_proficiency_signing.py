"""Personal attestations about an externally supplied event."""

from datetime import date

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core import signoffs
from core.models import AuditEvent, RecordRevision, SignOff
from core.modules import ModuleOff
from locations.models import PerformingLaboratory
from nonconformance import proficiency
from nonconformance import proficiency_signing as attest
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_capa_pages import hidden_fields
from tests.signing_helpers import signing_data

pytestmark = pytest.mark.django_db


@pytest.fixture
def event(module_on, lead, tech):
    return proficiency.create_event(
        actor=lead,
        program="Example program review",
        reference="SPR-01",
        due_on=date(2027, 4, 15),
        laboratory=PerformingLaboratory.objects.create(name="Example North", code="EN"),
        analyst=tech,
        director=lead,
    )


def _submission(event, actor):
    return {
        "event": event,
        "actor": actor,
        "expected_revision": event.revision,
        "shown_digest": attest.preview(event, actor)["digest"],
        "request_ref": "example-request",
        "proof": None,
    }


def test_director_reviews_the_exact_analyst_attestation(event, tech, lead):
    analyst_preview = attest.preview(event, tech)
    assert analyst_preview["meaning"] == "Verified"
    facts = analyst_preview["facts"]
    assert facts["program"] == "Example program review" and facts["reference"] == "SPR-01"
    assert facts["number"] == event.number and facts["due_on"] == "2027-04-15"
    assert facts["laboratory"] == {"id": event.laboratory_id, "label": "Example North"}
    assert facts["analyst"]["id"] == tech.pk and facts["director"]["id"] == lead.pk
    assert facts["analyst_attestation"] is None
    assert "score" not in facts and "evaluation" not in facts

    event = attest.sign_analyst(**_submission(event, tech))
    analyst = event.analyst_sign_off
    assert analyst.signed_by == tech and analyst.request_ref == "example-request"
    assert analyst.record_revision == event.revision - 1
    assert signoffs.signed(analyst)["record"] == facts
    assert attest.analyst_intact(event) and not attest.signatures_intact(event)

    tech.first_name = "Alex"
    tech.save(update_fields=["first_name"])
    event.refresh_from_db()
    shown = attest.preview(event, lead)
    assert shown["meaning"] == "Reviewed"
    assert shown["facts"]["analyst"]["name"] == "Alex"
    receipt = shown["facts"]["analyst_attestation"]
    assert receipt["id"] == analyst.pk and receipt["checksum"] == analyst.checksum
    assert receipt["name"] == analyst.signer_name == tech.username
    assert receipt["statement"] == facts["statement"]
    event = attest.sign_director(**_submission(event, lead))
    director = event.director_sign_off
    assert director.signed_by == lead and director.record_revision == event.revision - 1
    assert signoffs.signed(director)["record"] == shown["facts"]
    assert attest.signatures_intact(event)
    assert (
        AuditEvent.objects.get(action="proficiency.director_signed").reason
        == shown["facts"]["statement"]
    )
    assert not attest.preview(event, tech) and not attest.preview(event, lead)

    # Evaluate receipts against the event and each other, including the exact prior signature.
    event.reference = "SPR-02"
    assert not attest.signatures_intact(event)
    event.reference = "SPR-01"
    event.analyst_sign_off.checksum = ""
    assert not attest.signatures_intact(event)


def test_each_step_belongs_to_its_assignee_once(event, tech, lead, lead2, portal):
    first = _submission(event, tech)
    for other in (lead, lead2, portal):
        assert attest.preview(event, other) is None
        with pytest.raises(PermissionDenied):
            attest.sign_analyst(**(first | {"actor": other}))
    with pytest.raises(ValidationError, match="analyst attestation"):
        attest.sign_director(**(first | {"actor": lead}))
    assert not SignOff.objects.exists()

    event = attest.sign_analyst(**first)
    with pytest.raises(ValidationError):
        attest.sign_analyst(**first)
    with pytest.raises(ValidationError, match="already signed"):
        attest.sign_analyst(**(first | {"expected_revision": event.revision}))
    second = _submission(event, lead)
    for other in (lead2, tech, portal):
        with pytest.raises(PermissionDenied):
            attest.sign_director(**(second | {"actor": other}))
    event = attest.sign_director(**second)
    with pytest.raises(ValidationError, match="already been reviewed"):
        attest.sign_director(**(second | {"expected_revision": event.revision}))
    assert SignOff.objects.count() == 2


@pytest.mark.parametrize("changed", ["laboratory", "director", "analyst"])
def test_renamed_party_requires_a_fresh_preview(event, tech, changed):
    displayed = _submission(event, tech)
    party = getattr(event, changed)
    field = "name" if changed == "laboratory" else "first_name"
    setattr(party, field, "New name")
    party.save(update_fields=[field])
    with pytest.raises(ValidationError, match="What you would sign changed"):
        attest.sign_analyst(**displayed)
    assert not SignOff.objects.exists()
    event.refresh_from_db()
    tech.refresh_from_db()
    assert attest.analyst_intact(attest.sign_analyst(**_submission(event, tech)))


def test_role_and_module_changes_take_effect_before_signing(event, tech, lead, module_on):
    event = attest.sign_analyst(**_submission(event, tech))
    displayed = _submission(event, lead)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    with pytest.raises(ModuleOff):
        attest.sign_director(**displayed)
    module_on.is_enabled = True
    module_on.save(update_fields=["is_enabled"])
    lead.groups.clear()
    with pytest.raises(PermissionDenied):
        attest.sign_director(**displayed)
    assert not SignOff.objects.filter(kind=attest.DIRECTOR).exists()


def test_both_assignments_are_rechecked_until_the_review_is_signed(event, tech, lead):
    event = attest.sign_analyst(**_submission(event, tech))
    displayed = _submission(event, lead)
    tech.groups.clear()
    assert attest.preview(event, lead) is None
    with pytest.raises(ValidationError, match="active staff member"):
        attest.sign_director(**displayed)
    assert attest.analyst_intact(event)
    assert not SignOff.objects.filter(kind=attest.DIRECTOR).exists()


def test_signing_and_its_revision_rollback_together(event, tech, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("Change unavailable")

    monkeypatch.setattr(RecordRevision.objects, "create", fail)
    with pytest.raises(RuntimeError, match="Change unavailable"):
        attest.sign_analyst(**_submission(event, tech))
    event.refresh_from_db()
    assert not event.analyst_sign_off_id
    assert not AuditEvent.objects.filter(action="proficiency.analyst_signed").exists()
    assert not SignOff.objects.exists()


def test_web_attestations_use_the_displayed_facts_and_fresh_signing_details(client, event):
    for role in ("analyst", "director"):
        actor = getattr(event, role)
        client.force_login(actor)
        url = reverse(f"nonconformance:proficiency-{role}", args=[event.pk])
        shown = client.get(url)
        assert shown.status_code == 200 and "Changes since the last signature" in shown.text
        data = hidden_fields(shown)
        preview = attest.preview(event, actor)
        assert data["shown_digest"] == preview["digest"]
        assert preview["facts"]["statement"] in shown.text
        if role == "director":
            assert event.analyst_sign_off.checksum in shown.text
        signed = client.post(url, {**data, **signing_data(actor, PASSWORD)})
        assert signed.status_code == 302
        event.refresh_from_db()
        signature = getattr(event, f"{role}_sign_off")
        assert signature.origin == "web" and signature.factors == ["username", "password"]
        assert signature.request_ref == signed["X-Request-ID"]
        assert signature.policy_revision == data["signing_policy_revision"]
        assert signature.signed_by == actor and signature.kind == preview["kind"]
        assert signoffs.signed(signature)["record"] == preview["facts"]
        assert PASSWORD not in signature.content
    assert attest.signatures_intact(event)


def test_web_signing_requires_current_history_and_confirmation(client, event, tech):
    client.force_login(tech)
    url = reverse("nonconformance:proficiency-analyst", args=[event.pk])
    shown = client.get(url)
    data = {**hidden_fields(shown), **signing_data(tech, PASSWORD)}
    rejected = client.post(url, {**data, "history_boundary": "previous"})
    assert rejected.status_code == 200 and "Review it before signing" in rejected.text
    assert PASSWORD not in rejected.text
    missing = client.post(url, {**data, "confirm_password": ""})
    assert missing.status_code == 200 and "Enter your password to sign" in missing.text
    assert not SignOff.objects.exists()
    assert AuditEvent.objects.filter(action="signing.refused", actor=tech).count() == 2
