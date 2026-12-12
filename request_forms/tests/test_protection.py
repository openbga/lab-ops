"""PostgreSQL storage and authorized reads of synthetic form answers."""

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.db import DatabaseError, connection, transaction

from approvals.work import _answers
from core import protection
from core.models import AuditEvent
from desk.emergency import has_hidden_patient_information
from request_forms.models import FieldKind, FieldValue
from request_forms.protection import reencrypt
from request_forms.selectors import client_values, staff_values
from request_forms.services import correct_values, reveal_value, update_field
from routing.facts import ticket_facts

from .conftest import PATIENT_SENTINEL, definition_of
from .test_values import current, portal_raise

pytestmark = pytest.mark.django_db

OLD = {"first": b"a" * 32}
NEW = {"second": b"b" * 32}


def stored():
    with connection.cursor() as cursor:
        cursor.execute("SELECT id, value::text, reason FROM request_forms_fieldvalue")
        return {pk: (value, reason) for pk, value, reason in cursor.fetchall()}


def test_forms_round_trip_at_capture_and_hide_until_reveal(
    settings, portal_user, agent, capable, pickup, catalog, monkeypatch
):
    settings.DATA_ENCRYPTION_KEYS = OLD
    pickup.fields.update(holds_patient_information=True)
    pickup.fields.create(
        key="sealed", label="Sealed", kind=FieldKind.YES_NO, holds_patient_information=True
    )
    item = catalog.items.get(code="TEST-BAG")
    ticket = portal_raise(
        portal_user,
        pickup,
        {
            "count": 3,
            "ready-at": "2026-08-13T14:00",
            "items": {item.pk: 2},
            "handling": "Frozen",
            "patient": PATIENT_SENTINEL,
            "sealed": False,
        },
    )
    rows = current(ticket)
    assert len(stored()) == len(rows) == 6
    for raw, note in stored().values():
        assert protection.current_key(json.loads(raw)["ciphertext"])
        assert note == ""
        assert PATIENT_SENTINEL not in raw and "TEST-BAG" not in raw
    assert rows["sealed"].value is False
    assert rows["count"].value == "3"
    assert rows["items"].value[0]["quantity"] == 2
    assert rows["ready-at"].value == "2026-08-13 14:00"
    assert rows["handling"].value == "Frozen"
    patient = rows["patient"]
    with monkeypatch.context() as patch:
        patch.setattr(protection, "reveal", lambda *_a, **_k: pytest.fail("Hidden answer read"))
        assert has_hidden_patient_information(ticket)
        details = staff_values(ticket, agent)
        assert len(details.rows) == 6 and not details.missing
        assert all(row.hidden and not row.lines for row in details.rows)
        with pytest.raises(FieldValue.DoesNotExist):
            reveal_value(actor=agent, value_id=patient.pk)
    assert reveal_value(actor=capable, value_id=patient.pk).value == PATIENT_SENTINEL
    assert any(row.lines == [PATIENT_SENTINEL] for row in client_values(ticket, portal_user).rows)
    assert PATIENT_SENTINEL not in str(
        AuditEvent.objects.get(action="request_form.value_revealed").after
    )


def test_later_mark_keeps_previous_answers_encrypted(settings, portal_user, pickup, admin, agent):
    settings.DATA_ENCRYPTION_KEYS = OLD
    ticket = portal_raise(portal_user, pickup, {"count": 3})
    row = current(ticket)["count"]
    before = stored()
    assert protection.current_key(json.loads(before[row.pk][0])["ciphertext"])
    key = f"answer.{row.field_id}"
    attempt = SimpleNamespace(answer_ids=[row.pk])
    assert ticket_facts(ticket)[key] == Decimal(3)
    assert _answers(ticket, [attempt], signed={})[1][row.pk] == (row.label, ["3"])
    update_field(
        actor=admin,
        field_id=row.field_id,
        expected_revision=row.field.revision,
        holds_patient_information=True,
        reason="Synthetic test mark",
    )
    assert stored() == before
    assert key not in ticket_facts(ticket)
    assert _answers(ticket, [attempt], signed={})[1] == {}
    assert staff_values(ticket, agent).rows[0].hidden


@pytest.mark.django_db(transaction=True)
def test_upgrade_correct_clear_rotate_and_preserve_guard(settings, portal_user, capable, pickup):
    settings.DATA_ENCRYPTION_KEYS = {}
    ticket = portal_raise(portal_user, pickup, {"count": 1, "patient": PATIENT_SENTINEL})
    original = current(ticket)["patient"]
    assert PATIENT_SENTINEL in stored()[original.pk][0]
    legacy_note = "labops:v1:plain-text-note"
    correct_values(
        actor=capable,
        request=ticket,
        expected_definition=definition_of(ticket),
        expected={"patient": original.pk},
        values={"patient": "labops:v1:typed-answer"},
        reason="",
        reason_code="typing",
        patient_note=legacy_note,
    )
    settings.DATA_ENCRYPTION_KEYS = OLD
    assert reencrypt(apps, connection) == 3
    previous = current(ticket)["patient"]
    assert previous.reason == legacy_note and previous.value == "labops:v1:typed-answer"
    for replacement in ["PT-REPLACED", ""]:
        correct_values(
            actor=capable,
            request=ticket,
            expected_definition=definition_of(ticket),
            expected={"patient": previous.pk},
            values={"patient": replacement},
            reason="",
            reason_code="typing",
            patient_note=f"Previous {PATIENT_SENTINEL}",
        )
        corrected = current(ticket)["patient"]
        assert corrected.replaces_id == previous.pk
        assert corrected.reason == f"Previous {PATIENT_SENTINEL}"
        assert corrected.value == (replacement or None)
        previous = corrected
    before = stored()
    assert not has_hidden_patient_information(ticket)
    assert before[corrected.pk][0] is None
    assert PATIENT_SENTINEL not in str(before) and "PT-REPLACED" not in str(before)
    settings.DATA_ENCRYPTION_KEYS = NEW
    with pytest.raises(protection.ProtectionError):
        reencrypt(apps, connection)
    assert stored() == before
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        FieldValue.objects.filter(pk=original.pk).update(value="overwrite")
    settings.DATA_ENCRYPTION_KEYS = NEW | OLD
    assert reencrypt(apps, connection) == 5
    assert reencrypt(apps, connection) == 0
    settings.DATA_ENCRYPTION_KEYS = NEW
    for value, reason in stored().values():
        assert value is None or protection.current_key(json.loads(value)["ciphertext"])
        assert not reason or protection.current_key(reason.strip())
    assert FieldValue.objects.get(pk=original.pk).value == PATIENT_SENTINEL
    assert current(ticket)["patient"].reason == f"Previous {PATIENT_SENTINEL}"
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        FieldValue.objects.filter(pk=corrected.pk).update(reason="overwrite")
