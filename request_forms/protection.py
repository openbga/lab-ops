"""Storage for filled form history.

An administrator may mark a field as patient information after intake. Protect every
answer and correction note when encryption is configured, so changing a mark never
requires rewriting immutable history or giving web workers control of its trigger.
"""

import json
from dataclasses import dataclass

from django.db import models, transaction
from django.db.models.functions import Cast
from django.db.models.query_utils import DeferredAttribute
from django.views.decorators.debug import sensitive_variables

from core import protection

ANSWER = "patient-answer"
NOTE = "patient-answer-note"


@dataclass(frozen=True, repr=False)
class _Stored:
    """Keep ciphertext until an authorized reader actually needs the value."""

    text: str
    purpose: str


@sensitive_variables()
def read(value):
    """Read a model attribute or a projected column returned by values_list()."""
    if not isinstance(value, _Stored):
        return value
    if not protection.is_protected(value.text):
        raise protection.ProtectionError()
    plain = protection.reveal(value.text, purpose=value.purpose)
    return json.loads(plain) if value.purpose == ANSWER else plain


class _ProtectedAttribute(DeferredAttribute):
    def __get__(self, instance, cls=None):
        value = super().__get__(instance, cls)
        if isinstance(value, _Stored):
            value = instance.__dict__[self.field.attname] = read(value)
        return value

    # Make this a data descriptor so reads go through __get__ even on loaded rows.
    def __set__(self, instance, value):
        instance.__dict__[self.field.attname] = value


@sensitive_variables()
def _answer(value):
    # A normalized answer is a scalar or a list, never a JSON object. Even a
    # user-entered string resembling a ciphertext is therefore unambiguous.
    return {"ciphertext": protection.protect(json.dumps(value), purpose=ANSWER)}


class AnswerField(models.JSONField):
    descriptor_class = _ProtectedAttribute

    def pre_save(self, model_instance, add):
        value = super().pre_save(model_instance, add)
        return _answer(value) if value is not None and protection.enabled() else value

    def from_db_value(self, value, expression, connection):
        value = super().from_db_value(value, expression, connection)
        if isinstance(value, dict) and "ciphertext" in value:
            return _Stored(value["ciphertext"], ANSWER)
        if value is not None and protection.enabled():
            raise protection.ProtectionError()
        return value


# The service strips both kinds of reason before writing them. A leading
# newline distinguishes ciphertext even from an old note that starts with
# the deployment's encryption prefix.
NOTE_MARKER = "\n"


@sensitive_variables()
def _note(value):
    return NOTE_MARKER + protection.protect(value, purpose=NOTE)


class CorrectionNoteField(models.TextField):
    descriptor_class = _ProtectedAttribute

    def pre_save(self, model_instance, add):
        value = super().pre_save(model_instance, add)
        return _note(value) if value and protection.enabled() else value

    def from_db_value(self, value, expression, connection):
        if value and value.startswith(NOTE_MARKER):
            return _Stored(value.removeprefix(NOTE_MARKER), NOTE)
        if value and protection.enabled():
            raise protection.ProtectionError()
        return value


@sensitive_variables()
def _rotate_answer(raw):
    if raw is None:
        return None
    value = json.loads(raw)
    if isinstance(value, dict) and "ciphertext" in value:
        text = value["ciphertext"]
        value = read(_Stored(text, ANSWER))
        if protection.current_key(text):
            return raw
    return json.dumps(_answer(value))


@sensitive_variables()
def _rotate_note(value):
    if not value:
        return value
    if value.startswith(NOTE_MARKER):
        text = value.removeprefix(NOTE_MARKER)
        plain = read(_Stored(text, NOTE))
        return value if protection.current_key(text) else _note(plain)
    return _note(value)


@sensitive_variables()
def reencrypt(apps, connection):
    """Convert or rotate under the maintenance transaction's exclusive table lock.

    Read the two physical columns as text so historical and live models work
    alike. The savepoint restores the guard if any row or key fails.
    """
    if not protection.enabled():
        return 0
    field_value = apps.get_model("request_forms", "FieldValue")
    rows = (
        field_value.objects.using(connection.alias)
        .order_by("pk")
        .values_list("pk", Cast("value", models.TextField()), Cast("reason", models.TextField()))
    )
    changed = 0
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE request_forms_fieldvalue DISABLE TRIGGER request_forms_value_immutable"
        )
        for pk, raw, note in rows.iterator(chunk_size=500):
            answer, reason = _rotate_answer(raw), _rotate_note(note)
            if (answer, reason) != (raw, note):
                cursor.execute(
                    "UPDATE request_forms_fieldvalue SET value = %s::jsonb, reason = %s "
                    "WHERE id = %s",
                    [answer, reason, pk],
                )
                changed += 1
        cursor.execute(
            "ALTER TABLE request_forms_fieldvalue ENABLE TRIGGER request_forms_value_immutable"
        )
    return changed
