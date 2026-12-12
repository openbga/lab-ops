"""Protected current values, ordinary history and the verified signature summary."""

# ruff: noqa: F811 - shared request-form fixtures
import pytest
from django.core.exceptions import PermissionDenied
from django.template.loader import render_to_string

from approvals import workflow
from approvals.tests.test_runtime import step
from approvals.tests.test_signed_decisions import decision
from core import signoffs
from core.models import AuditEvent
from desk.record.answers import read_answers
from desk.record.errors import ExportUnavailable
from links.models import ExternalSystem
from links.services import add_link, remove_link
from request_forms.models import FieldKind
from request_forms.tests.conftest import (  # noqa: F401
    PATIENT_SENTINEL,
    admin,
    capable,
    catalog,
    logistics,
    pickup,
    pickup_category,
)
from request_forms.tests.test_record_history import correct
from request_forms.tests.test_values import current, staff_raise

from .test_contract import new_request

pytestmark = pytest.mark.django_db


def _render(actor, ticket, *, include_patient=False):
    answers = read_answers(actor, ticket, include_patient=include_patient)
    return answers, render_to_string(
        "desk/record/_answers.html", {"answers": answers, "include_patient": include_patient}
    )


def test_only_current_patient_answers_at_capture_or_now_are_revealed(settings, capable, pickup):
    settings.DATA_ENCRYPTION_KEYS = {"synthetic": b"z" * 32}
    ticket = staff_raise(
        capable, pickup, {"count": 2, "patient": PATIENT_SENTINEL, "tracking": "Former tracking"}
    )
    correct(ticket, capable, {"count": 4}, "Recounted")
    correct(
        ticket,
        capable,
        {"count": 5, "patient": "Current protected", "tracking": "Later protected"},
        "Shared correction reason",
        reason_code="typing",
        patient_note="Restricted correction note",
    )
    pickup.fields.filter(key="patient").update(holds_patient_information=False)
    pickup.fields.filter(key="tracking").update(holds_patient_information=True)
    reveals = AuditEvent.objects.filter(action="request_form.value_revealed")
    ordinary, body = _render(capable, ticket)
    assert "Number of coolers [count]" in body and "Recounted" in body
    assert "Before · " in body and "After · " in body and "History is incomplete" in body
    assert not ordinary.patient_targets and not reveals.exists()
    assert "Patient identifier" not in body and "Tracking" not in body
    assert "Current protected" not in body and "Later protected" not in body

    disclosed, full = _render(capable, ticket, include_patient=True)
    for copy in (body, full):
        for private in (
            "Shared correction reason",
            "Restricted correction note",
            PATIENT_SENTINEL,
            "Former tracking",
        ):
            assert private not in copy
    assert full.count("Current protected") == full.count("Later protected") == 1
    assert ordinary.history == disclosed.history
    rows = current(ticket)
    assert set(disclosed.patient_targets) == {rows["patient"], rows["tracking"]}
    assert set(reveals.values_list("after__value_id", flat=True)) == {
        rows["patient"].pk,
        rows["tracking"].pk,
    }


def test_current_patient_choices_keep_commas_within_a_choice(capable, pickup):
    pickup.fields.filter(key="handling").update(
        kind=FieldKind.MULTIPLE_CHOICE,
        holds_patient_information=True,
        choices=["Morning, East", "Afternoon"],
    )
    ticket = staff_raise(capable, pickup, {"count": 1, "handling": ["Morning, East", "Afternoon"]})
    _, body = _render(capable, ticket, include_patient=True)
    assert body.count("Morning, East\nAfternoon") == 1
    assert "Morning, East, Afternoon" not in body


def test_cleared_answer_has_no_reveal_or_access_target(capable, pickup):
    ticket = staff_raise(capable, pickup, {"count": 1, "patient": PATIENT_SENTINEL})
    correct(ticket, capable, {"patient": ""}, reason_code="typing", patient_note="Cleared note")
    answers, body = _render(capable, ticket, include_patient=True)
    assert PATIENT_SENTINEL not in body and "Cleared note" not in body
    assert not answers.patient_targets and not answers.patient_values
    assert not AuditEvent.objects.filter(action="request_form.value_revealed").exists()


def test_only_the_active_key_can_be_included_even_without_a_form(
    settings, agent, capable, category
):
    settings.DATA_ENCRYPTION_KEYS = {"synthetic": b"z" * 32}
    ticket = new_request(agent, category)
    system = ExternalSystem.objects.create(key="example", name="Example system")

    def attach(identifier):
        attachment, _ = add_link(
            actor=capable,
            request_id=ticket.pk,
            system=system,
            record_type="participant",
            identifier_scheme="Reference",
            identifier=identifier,
        )
        return attachment

    old = attach("FORMER-000001")
    remove_link(
        actor=capable, attachment_id=old.pk, reason_code="wrong_person", note="Removal note"
    )
    active = attach("ACTIVE-000002")
    reveals = AuditEvent.objects.filter(action="external_link.person_revealed")
    with pytest.raises(PermissionDenied):
        read_answers(agent, ticket, include_patient=True)
    ordinary, body = _render(capable, ticket)
    assert ordinary.history is None and "This ticket has no form" in body
    assert "ACTIVE-000002" not in body and not ordinary.key_targets and not reveals.exists()

    disclosed, full = _render(capable, ticket, include_patient=True)
    assert "Research participant key · Example system · Reference" in full
    assert "ACTIVE-000002" in full and "FORMER-000001" not in full and "Removal note" not in full
    assert disclosed.key_targets == [active]
    assert reveals.get().after["attachment"] == active.pk
    settings.DATA_ENCRYPTION_KEYS = {"other": b"a" * 32}
    with pytest.raises(ExportUnavailable, match="could not be read"):
        read_answers(capable, ticket, include_patient=True)


def test_signature_keeps_verified_revision_or_blocks_export(
    agent, admin, capable, pickup, monkeypatch
):
    step(pickup, 1, admin, require_signature=True)
    ticket = staff_raise(capable, pickup, {"count": 1, "patient": PATIENT_SENTINEL})
    workflow.sign_decision(**decision(ticket, admin))
    correct(ticket, agent, {"count": 2}, "Recounted")
    answers, body = _render(agent, ticket)
    (signature,) = answers.history.signatures
    assert "Review 1 · Approved" in body and signature.checksum in body
    assert "Revision 1 · Verified" in body and PATIENT_SENTINEL not in body
    pickup.fields.filter(key="count").update(holds_patient_information=True)
    _, withheld = _render(agent, ticket)
    assert "Revision unavailable · Verified" in withheld
    monkeypatch.setattr(signoffs, "intact", lambda _: False)
    with pytest.raises(ExportUnavailable, match="signature could not be verified"):
        read_answers(capable, ticket, include_patient=True)
    assert not AuditEvent.objects.filter(action="request_form.value_revealed").exists()
