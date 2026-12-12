"""An encrypted demonstration keeps form history and disclosure accounting usable."""

import pytest
from django.core.management import call_command

from accounts.models import User
from core.encryption_maintenance import require_current_key
from core.history import read_history
from core.models import DataEncryptionState
from links.services import search_person_key
from privacy.disclosure_services import export_accounting
from privacy.models import Disclosure
from request_forms.definition import read_for_correction
from request_forms.models import FilledForm
from request_forms.services import correct_values, reveal_value

PERSON = "TEST-ACCOUNTING-4791"
CORRECTED = "PT-TEST-REPLACEMENT"
NOTE = "Checked the synthetic patient reference."


def accounting(actor):
    disclosure = Disclosure.objects.get(person__isnull=False)
    assert search_person_key(actor=actor, key=PERSON) == [disclosure.ticket_id]
    assert search_person_key(actor=actor, key=PERSON.lower()) == []
    rows = export_accounting(
        actor=actor,
        ticket_id=disclosure.ticket_id,
        expected_revision=disclosure.ticket.revision,
        person_id=disclosure.person_id,
        link_revision=disclosure.person.link.revision,
        start=disclosure.disclosed_on,
        end=disclosure.disclosed_on,
    )
    assert [row[1] for row in rows] == [disclosure.recipient]
    assert PERSON not in repr(rows)
    return rows


@pytest.mark.django_db(transaction=True)
def test_encrypted_demo_history_accounting_and_reset(settings, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "separate-admin-password-only")
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    first = {"first": b"A" * 32}
    second = {"second": b"B" * 32}
    settings.DATA_ENCRYPTION_KEYS = first
    call_command("rotate_data_key")
    call_command("seed_demo", verbosity=0)

    actor = User.objects.get(username="demo_supervisor")
    rows = accounting(actor)
    form = FilledForm.objects.get(template_key="add-on")
    patient = form.values.get(key="patient-identifier")
    ordinary = form.values.get(key="tests", superseded_at=None)
    correct_values(
        actor=actor,
        request=form.request,
        expected_definition=read_for_correction(form).token,
        expected={patient.key: patient.pk, ordinary.key: ordinary.pk},
        values={patient.key: CORRECTED, ordinary.key: "Magnesium only"},
        reason="Updated by phone.",
        reason_code="typing",
        patient_note=NOTE,
    )
    history = read_history(actor, "ticket-form", form.request_id)
    latest = history.revisions[-1]
    assert not history.incomplete and latest.reason == "Updated by phone."
    (change,) = latest.changes
    assert (change.before, change.after) == (ordinary.value, "Magnesium only")
    for hidden in (patient.value, CORRECTED, NOTE):
        assert hidden not in repr(history)

    settings.DATA_ENCRYPTION_KEYS = second | first
    call_command("rotate_data_key")
    settings.DATA_ENCRYPTION_KEYS = second
    require_current_key()
    assert read_history(actor, "ticket-form", form.request_id) == history
    replacement = form.values.get(replaces=patient)
    revealed = reveal_value(actor=actor, value_id=replacement.pk)
    assert (revealed.value, revealed.reason) == (CORRECTED, NOTE)
    assert accounting(actor) == rows

    activated = DataEncryptionState.objects.get().activated_at
    call_command("reset_demo", interactive=False, verbosity=0)
    require_current_key()
    assert DataEncryptionState.objects.get().activated_at == activated
    accounting(User.objects.get(username="demo_supervisor"))
    fresh = FilledForm.objects.get(template_key="add-on")
    assert fresh.values.get(key=patient.key).value == patient.value
