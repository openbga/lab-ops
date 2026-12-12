"""Save personnel changes and their private history under current access and assignment locks."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.utils import timezone

from accounts.acting import hold_actor, share_access
from accounts.models import User
from accounts.roles import ROLES, held_roles
from core import history
from core.audit import record_event
from core.modules import lock_enabled
from documents.models import Version
from documents.selectors import in_effect
from documents.services import laboratory_today
from jobs.actor import is_system_account
from jobs.locks import share_lock
from training.policies import MODULE
from training.services import _documents_on, _text

from . import evidence, selectors
from .models import Credential, CredentialKind, PersonnelFile


def hold_people(actor, person_ids, *, supervisor_id=None, manage=True, active=True, admin=False):
    """Hold personnel access to the selected people in a single, consistent lock order."""
    # Take access gates in order. The person row serializes first assignments
    # when there is no personnel file yet. All later changes and downloads
    # lock the assignment before the credential and check its current owner.
    person_ids = sorted(set(person_ids))
    share_access([getattr(actor, "pk", None), *person_ids, supervisor_id])
    current = hold_actor(actor)
    if current is None or is_system_account(current):
        raise PermissionDenied
    roles = held_roles(current)
    if not roles.intersection(ROLES) or (admin and "admin" not in roles):
        raise PermissionDenied
    lock_enabled(MODULE)
    people = list(
        User.objects.select_for_update(no_key=True).filter(pk__in=person_ids).order_by("pk")
    )
    if len(people) != len(person_ids):
        raise Http404
    records = {
        row.person_id: row
        for row in PersonnelFile.objects.select_for_update()
        .filter(person_id__in=person_ids)
        .order_by("person_id")
    }
    for person in people:
        record = records.get(person.pk)
        if not (
            "admin" in roles
            or (not manage and current.pk == person.pk)
            or ("supervisor" in roles and record and record.supervisor_id == current.pk)
        ):
            raise PermissionDenied
        if active and (is_system_account(person) or not held_roles(person).intersection(ROLES)):
            raise ValidationError("This staff member is no longer eligible for new records.")
    return current, people, records


def _hold(actor, person_id, **options):
    current, people, records = hold_people(actor, [person_id], **options)
    return current, people[0], records.get(person_id)


def hold_reader(*, actor, person_id):
    """Hold permission for a download or export through the caller's transaction."""
    current, _, _ = _hold(actor, person_id, manage=False, active=False)
    return current


def _check_revision(record, expected):
    if type(expected) is not int or expected != (record.revision if record else 0):
        raise ValidationError("This record changed. Reload it and check the latest entry.")


def _log(actor, record, action):
    # Free text, including correction reasons, belongs only in scoped history.
    record_event(
        actor=actor,
        action=f"training.{action}",
        obj=record,
        before={"revision": record.revision - 1} if record.revision > 1 else {},
        after={"revision": record.revision},
    )


def _assign(actor, person, record, field, value, action):
    if getattr(record, field, None) == value:
        raise ValidationError("Choose a different assignment or clear the current one.")
    if record is None:
        record = PersonnelFile.objects.create(person=person, created_by=actor, **{field: value})
        history.track("personnel_file", record, created=True)
    else:
        history.track("personnel_file", record)
        setattr(record, field, value)
        record.revision += 1
        record.save(update_fields=[field, "revision"])
    _log(actor, record, action)
    return record


@transaction.atomic
@history.change
def set_supervisor(*, actor, person, expected_revision, supervisor, reason):
    supervisor_id = supervisor.pk if isinstance(supervisor, User) else None
    actor, person, record = _hold(
        actor, person.pk, supervisor_id=supervisor_id, admin=True, active=supervisor is not None
    )
    _check_revision(record, expected_revision)
    _text("reason", reason)
    if supervisor is not None:
        if supervisor_id == person.pk:
            raise ValidationError({"supervisor": "Choose someone other than this staff member."})
        if (
            not share_lock(User, [supervisor_id], mode="key share")
            or not selectors.supervisors().filter(pk=supervisor_id).exists()
        ):
            raise ValidationError({"supervisor": "Choose an active supervisor."})
    return _assign(actor, person, record, "supervisor_id", supervisor_id, "supervisor_changed")


@transaction.atomic
@history.change
def set_position(*, actor, person, expected_revision, version, reason):
    actor, person, record = _hold(actor, person.pk, active=version is not None)
    _documents_on()
    _check_revision(record, expected_revision)
    _text("reason", reason)
    version_id = version.pk if isinstance(version, Version) else None
    if version is not None and (
        not share_lock(Version, [version_id])
        or not selectors._positions(in_effect(laboratory_today())).filter(pk=version_id).exists()
    ):
        raise ValidationError({"version": "Choose a staff document currently in effect."})
    return _assign(actor, person, record, "position_version_id", version_id, "position_changed")


def _facts(kind, name, issuer, identifier, issued_on, valid_until):
    if kind not in CredentialKind.values:
        raise ValidationError({"kind": "Choose a credential type."})
    if type(issued_on) is not date:
        raise ValidationError({"issued_on": "Enter the issue date."})
    if valid_until is not None and (type(valid_until) is not date or valid_until < issued_on):
        raise ValidationError({"valid_until": "Enter the issue date or a later date."})
    return {
        "kind": kind,
        "name": _text("name", name, 160),
        "issuer": _text("issuer", issuer, 160),
        "identifier": _text("identifier", identifier, 100, required=False),
        "issued_on": issued_on,
        "valid_until": valid_until,
    }


@transaction.atomic
@history.change
def add_credential(
    *, actor, person, kind, name, issuer, issued_on, identifier="", valid_until=None, files=()
):
    actor, person, _ = _hold(actor, person.pk)
    facts = _facts(kind, name, issuer, identifier, issued_on, valid_until)
    record = Credential.objects.create(person=person, created_by=actor, **facts)
    history.track("personnel_credential", record, created=True)
    record.evidence = evidence._replace(actor=actor, credential=record, files=files)
    if record.evidence_id:
        record.save(update_fields=["evidence"])
    _log(actor, record, "credential_added")
    return record


def _credential(actor, credential, expected_revision, reason, *, active):
    actor, person, _ = _hold(actor, credential.person_id, active=active)
    record = Credential.objects.select_for_update().filter(person=person, pk=credential.pk).first()
    if record is None:
        raise Http404
    _check_revision(record, expected_revision)
    if record.withdrawn_at:
        raise ValidationError("This credential has already been withdrawn.")
    _text("reason", reason)
    history.track("personnel_credential", record)
    return actor, record


@transaction.atomic
@history.change
def update_credential(
    *,
    actor,
    credential,
    expected_revision,
    kind,
    name,
    issuer,
    identifier,
    issued_on,
    valid_until,
    files=(),
    remove_file=False,
    reason,
):
    actor, record = _credential(actor, credential, expected_revision, reason, active=True)
    facts = _facts(kind, name, issuer, identifier, issued_on, valid_until)
    if type(remove_file) is not bool:
        raise ValidationError({"remove_file": "Choose whether to remove the file."})
    item = evidence._replace(actor=actor, credential=record, files=files, remove_file=remove_file)
    if record.evidence_id == getattr(item, "pk", None) and all(
        getattr(record, key) == value for key, value in facts.items()
    ):
        raise ValidationError("Change at least one credential detail or the attached file.")
    for key, value in facts.items():
        setattr(record, key, value)
    record.evidence = item
    record.revision += 1
    record.save(update_fields=[*facts, "evidence", "revision"])
    _log(actor, record, "credential_updated")
    return record


@transaction.atomic
@history.change
def withdraw_credential(*, actor, credential, expected_revision, reason):
    actor, record = _credential(actor, credential, expected_revision, reason, active=False)
    record.withdrawn_by = actor
    record.withdrawn_at = timezone.now()
    record.withdrawal_reason = reason
    record.revision += 1
    record.save(update_fields=["withdrawn_by", "withdrawn_at", "withdrawal_reason", "revision"])
    _log(actor, record, "credential_withdrawn")
    return record
