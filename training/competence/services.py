"""Append independently reported decisions without changing anyone's permissions."""

from datetime import date

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404

from accounts.acting import share_access
from accounts.models import User
from accounts.roles import ROLES, held_roles
from core.audit import record_event
from core.signoffs import name_of
from documents.services import laboratory_today
from jobs.locks import share_lock
from training.policies import reader
from training.services import _manager, _text

from .models import (
    MAX_ELEMENTS,
    Assessment,
    AssessmentElement,
    AssessmentRecord,
    Authorization,
    AuthorizationRecord,
    Outcome,
    Withdrawal,
)


def _staff_name(person_id):
    if share_lock(User, [person_id]):
        person = User.objects.get(pk=person_id)
        if not person.is_machine and held_roles(person).intersection(ROLES):
            return name_of(person)
    raise ValidationError({"person": "Choose an active staff member."})


def _new(actor, person, model, field, value):
    person_id = person.pk if isinstance(person, User) else None
    share_access([actor.pk, person_id])
    manager = _manager(actor)
    name = _staff_name(person_id)
    label = _text(field, value, 200)
    try:
        record = model.objects.create(person_id=person_id, **{field: label})
    except IntegrityError as exc:
        if exc.__cause__.diag.constraint_name != f"training_person_{field}":
            raise
        raise ValidationError(
            {field: f"This person already has a record for this {field}. Open it to add an entry."}
        ) from exc
    return manager, record, name


def _current(actor, model, record_id, expected_revision):
    # The subject is immutable. Read its ID first to take both account gates
    # in order, then recheck the caller, module and latest entry under lock.
    reader(actor, manager=True)
    person_id = model.objects.filter(pk=record_id).values_list("person_id", flat=True).first()
    if person_id is None:
        raise Http404
    share_access([actor.pk, person_id])
    manager = _manager(actor)
    record = model.objects.select_for_update().get(pk=record_id)
    current = record.entries.order_by("-number").first()
    if current is None:
        raise Http404
    if type(expected_revision) is not int or current.revision != expected_revision:
        raise ValidationError("This record changed. Reload it and check the latest entry.")
    return manager, current


def _day(field, value, earliest=None):
    if type(value) is not date or value > laboratory_today():
        raise ValidationError({field: "Enter today or an earlier date."})
    if earliest and value < earliest:
        raise ValidationError({field: f"Enter {earliest.isoformat()} or a later date."})
    return value


def _payload(entry):
    # Only link the frozen evidence in the general audit log.
    facts = {"entry": entry.pk, "number": entry.number}
    if isinstance(entry, Authorization):
        facts["withdrawal"] = None if entry.active else entry.withdrawal.pk
    return facts


def _log(entry, action, previous=None):
    record_event(
        actor=entry.recorded_by,
        action=action,
        obj=entry.record,
        before=_payload(previous) if previous else {},
        after=_payload(entry),
        reason=getattr(entry, "reason", ""),
    )


def _elements(rows, assessed_on):
    if not isinstance(rows, (list, tuple)) or not 1 <= len(rows) <= MAX_ELEMENTS:
        raise ValidationError({"elements": f"Enter 1 to {MAX_ELEMENTS} elements."})
    names = set()
    elements = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValidationError({"elements": "Enter a name, date and method for each element."})
        name = _text("elements", row.get("name"), 200)
        if name.casefold() in names:
            raise ValidationError({"elements": "Enter each element only once."})
        names.add(name.casefold())
        day = row.get("assessed_on")
        if type(day) is not date or day > assessed_on:
            raise ValidationError(
                {"elements": "Element dates must be on or before the assessment date."}
            )
        elements.append(
            {"name": name, "assessed_on": day, "method": _text("elements", row.get("method"), 150)}
        )
    return elements


def _facts(
    previous, *, assessed_on, assessor, assessor_role, outcome, repeat_months, elements, note=""
):
    _day("assessed_on", assessed_on)
    if previous and not previous.voided and assessed_on < previous.assessed_on:
        raise ValidationError(
            {"assessed_on": "Enter the previous assessment date or a later date."}
        )
    if outcome not in Outcome.values:
        raise ValidationError({"outcome": "Choose an assessment outcome."})
    if type(repeat_months) is not int or not 1 <= repeat_months <= 1200:
        raise ValidationError({"repeat_months": "Enter a whole number from 1 to 1,200."})
    fields = {
        "assessed_on": assessed_on,
        "assessor": _text("assessor", assessor, 300),
        "assessor_role": _text("assessor_role", assessor_role, 150),
        "outcome": outcome,
        "repeat_months": repeat_months,
        "note": _text("note", note, required=False),
    }
    return fields, _elements(elements, assessed_on)


def _append(manager, record, name, fields, rows, *, previous=None, reason="", voided=False):
    entry = Assessment.objects.create(
        record=record,
        number=previous.number + 1 if previous else 1,
        recorded_by=manager,
        recorded_name=name_of(manager),
        name=name,
        element_count=len(rows),
        reason=reason,
        voided=voided,
        **fields,
    )
    AssessmentElement.objects.bulk_create(
        [AssessmentElement(assessment=entry, **row) for row in rows]
    )
    action = "voided" if voided else "corrected" if reason else "recorded"
    _log(entry, f"training.assessment_{action}", previous)
    return entry


@transaction.atomic
def record_assessment(*, actor, person, area, **facts):
    manager, record, name = _new(actor, person, AssessmentRecord, "area", area)
    return _append(manager, record, name, *_facts(None, **facts))


@transaction.atomic
def reassess(*, actor, record_id, expected_revision, **facts):
    manager, latest = _current(actor, AssessmentRecord, record_id, expected_revision)
    name = _staff_name(latest.record.person_id)
    return _append(manager, latest.record, name, *_facts(latest, **facts), previous=latest)


def _original(latest):
    if latest.voided:
        raise ValidationError("This assessment has already been voided.")
    return list(latest.elements.values("name", "assessed_on", "method"))


@transaction.atomic
def correct_assessment(*, actor, record_id, expected_revision, reason, **facts):
    manager, latest = _current(actor, AssessmentRecord, record_id, expected_revision)
    reason = _text("reason", reason)
    original = _original(latest)
    # A correction may move the date back to the preceding assessment, even
    # if the current assessment has already been corrected several times.
    entries = latest.record.entries.order_by("-number")
    start = entries.filter(reason="").values("number")[:1]
    previous = entries.filter(number__lt=start).first()
    fields, rows = _facts(previous, **facts)
    if original == rows and all(getattr(latest, key) == value for key, value in fields.items()):
        raise ValidationError("Change at least one assessment detail or element.")
    return _append(
        manager, latest.record, latest.name, fields, rows, previous=latest, reason=reason
    )


@transaction.atomic
def void_assessment(*, actor, record_id, expected_revision, reason):
    manager, latest = _current(actor, AssessmentRecord, record_id, expected_revision)
    fields = {
        key: getattr(latest, key)
        for key in ("assessed_on", "assessor", "assessor_role", "outcome", "repeat_months", "note")
    }
    return _append(
        manager,
        latest.record,
        latest.name,
        fields,
        _original(latest),
        previous=latest,
        reason=_text("reason", reason),
        voided=True,
    )


def _grant(manager, record, name, authorizer, granted_on, note, previous=None):
    entry = Authorization.objects.create(
        record=record,
        number=previous.number + 1 if previous else 1,
        name=name,
        recorded_by=manager,
        recorded_name=name_of(manager),
        authorizer=_text("authorizer", authorizer, 300),
        granted_on=_day(
            "granted_on", granted_on, previous.withdrawal.withdrawn_on if previous else None
        ),
        note=_text("note", note, required=False),
    )
    _log(entry, "training.authorization_granted", previous)
    return entry


@transaction.atomic
def grant_authorization(*, actor, person, task, authorizer, granted_on, note=""):
    manager, record, name = _new(actor, person, AuthorizationRecord, "task", task)
    return _grant(manager, record, name, authorizer, granted_on, note)


@transaction.atomic
def regrant_authorization(*, actor, record_id, expected_revision, authorizer, granted_on, note=""):
    manager, latest = _current(actor, AuthorizationRecord, record_id, expected_revision)
    if latest.active:
        raise ValidationError("This authorization is still active.")
    name = _staff_name(latest.record.person_id)
    return _grant(manager, latest.record, name, authorizer, granted_on, note, latest)


@transaction.atomic
def withdraw_authorization(
    *, actor, record_id, expected_revision, withdrawn_by, withdrawn_on, reason
):
    manager, latest = _current(actor, AuthorizationRecord, record_id, expected_revision)
    if not latest.active:
        raise ValidationError("This authorization has already been withdrawn.")
    before = _payload(latest)
    withdrawal = Withdrawal.objects.create(
        authorization=latest,
        recorded_by=manager,
        recorded_name=name_of(manager),
        withdrawn_by=_text("withdrawn_by", withdrawn_by, 300),
        withdrawn_on=_day("withdrawn_on", withdrawn_on, latest.granted_on),
        reason=_text("reason", reason),
    )
    record_event(
        actor=manager,
        action="training.authorization_withdrawn",
        obj=latest.record,
        before=before,
        after=_payload(latest),
        reason=withdrawal.reason,
    )
    return latest
