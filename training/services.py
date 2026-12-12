"""Append a session, correction or review under staff, module and record locks."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404

from accounts.acting import hold_actor, share_access
from accounts.models import User
from accounts.roles import ROLES, held_roles
from core.audit import record_event
from core.modules import ModuleOff, lock_enabled
from core.signoffs import name_of
from documents.models import Version
from documents.selectors import in_effect
from documents.services import laboratory_today
from jobs.locks import share_lock

from .models import (
    MAX_ATTENDEES,
    Attendance,
    Review,
    TrainingRecord,
    TrainingRevision,
    TrainingType,
)
from .policies import MODULE, may_manage


def _manager(actor):
    manager = hold_actor(actor)
    if manager is None or not may_manage(manager):
        raise PermissionDenied
    lock_enabled(MODULE)
    return manager


def _documents_on():
    try:
        lock_enabled("documents")
    except ModuleOff as exc:
        # This is a dependency, not the switch of the page being served.
        raise Http404("Controlled documents are unavailable.") from exc


def _locked(record_id, expected_revision):
    record = TrainingRecord.objects.select_for_update().filter(pk=record_id).first()
    if record is None:
        raise Http404
    latest = record.revisions.select_related("review").order_by("-number").first()
    if latest is None:
        raise Http404
    if type(expected_revision) is not int or latest.revision != expected_revision:
        raise ValidationError("This training record changed. Reload it and check the latest entry.")
    if latest.version_id:
        _documents_on()
    return latest


def _text(field, value, limit=2000, *, required=True):
    if not isinstance(value, str) or "\x00" in value:
        raise ValidationError({field: "Enter valid text."})
    value = value.strip()
    if required and not value:
        raise ValidationError({field: "This field is required."})
    if len(value) > limit:
        raise ValidationError({field: f"Enter at most {limit:,} characters."})
    return value


def _dates(completed_on, expires_on, repeat_months):
    if type(completed_on) is not date or completed_on > laboratory_today():
        raise ValidationError({"completed_on": "Enter today or an earlier date."})
    if expires_on is not None:
        if type(expires_on) is not date or expires_on <= completed_on:
            raise ValidationError({"expires_on": "Enter a date after the training."})
        if repeat_months is not None:
            raise ValidationError({"repeat_months": "Choose an expiry date or a repeat interval."})
    if repeat_months is not None and (
        type(repeat_months) is not int or not 1 <= repeat_months <= 1200
    ):
        raise ValidationError({"repeat_months": "Enter a whole number from 1 to 1,200."})


def _version(version, completed_on):
    if version is None:
        return None
    _documents_on()
    if (
        not isinstance(version, Version)
        or not share_lock(Version, [version.pk])
        or not in_effect(completed_on).filter(pk=version.pk).exists()
    ):
        raise ValidationError({"version": "Choose a version in effect on the date of training."})
    return version.pk


def _roster(ids, job_titles, kind, previous):
    # Retaining an existing attendee must preserve the name as recorded, even if
    # the account has since been renamed or has left the laboratory.
    names = dict(previous.attendees.values_list("person_id", "name")) if previous else {}
    newcomers = ids - names.keys()
    share_lock(User, newcomers)
    for user in User.objects.filter(pk__in=newcomers).order_by("pk"):
        if not user.is_machine and held_roles(user).intersection(ROLES):
            names[user.pk] = name_of(user)
    if not ids <= names.keys():
        raise ValidationError({"attendees": "Choose active staff for new attendees."})
    if job_titles is None:
        job_titles = {}
    if not isinstance(job_titles, dict) or not job_titles.keys() <= ids:
        raise ValidationError({"job_titles": "Give job titles only for those attending."})
    rows = []
    for pk in sorted(ids):
        title = _text("job_titles", job_titles.get(pk, ""), 150, required=False)
        if kind == TrainingType.BLOODBORNE and not title:
            raise ValidationError({"job_titles": "Enter a job title for each attendee."})
        if kind != TrainingType.BLOODBORNE and title:
            raise ValidationError({"job_titles": "Leave job titles empty for this record type."})
        rows.append(Attendance(person_id=pk, name=names[pk], job_title=title))
    return rows


def _details(
    *,
    kind,
    completed_on,
    method,
    trainer,
    topic="",
    version=None,
    expires_on=None,
    repeat_months=None,
    summary="",
    trainer_qualifications="",
    materials="",
    trainer_address="",
    certification="",
):
    if kind not in TrainingType.values:
        raise ValidationError({"kind": "Choose a training type."})
    _dates(completed_on, expires_on, repeat_months)
    topic = _text("topic", topic, 200, required=False)
    if version is None and not topic:
        raise ValidationError({"topic": "Enter a topic or choose a document version."})
    fields = {
        "kind": kind,
        "completed_on": completed_on,
        "method": _text("method", method, 150),
        "trainer": _text("trainer", trainer, 300),
        "topic": topic,
        "version_id": _version(version, completed_on),
        "expires_on": expires_on,
        "repeat_months": repeat_months,
        "summary": _text(
            "summary", summary, required=kind not in (TrainingType.GENERAL, TrainingType.SHIPPING)
        ),
    }
    for field, value, applies in (
        ("trainer_qualifications", trainer_qualifications, TrainingType.BLOODBORNE),
        ("materials", materials, TrainingType.SHIPPING),
        ("trainer_address", trainer_address, TrainingType.SHIPPING),
        ("certification", certification, TrainingType.SHIPPING),
    ):
        fields[field] = _text(field, value, required=kind == applies)
        if fields[field] and kind != applies:
            raise ValidationError({field: "Leave this field empty for this training type."})
    return fields


def _payload(item):
    # The frozen facts and names are held on the linked revision, outside the general audit log.
    return {
        "revision": item.pk,
        "number": item.number,
        "attendees": item.attendee_count,
        "review": item.review.pk if hasattr(item, "review") else None,
    }


@transaction.atomic
def create_record(*, actor, attendees, **fields):
    return _record(actor, attendees, None, None, "", **fields)


@transaction.atomic
def correct_record(*, actor, record_id, expected_revision, reason, attendees, **fields):
    if record_id is None:
        raise Http404
    return _record(actor, attendees, record_id, expected_revision, reason, **fields)


def _record(actor, attendees, record_id, expected_revision, reason, *, job_titles=None, **fields):
    people = list(attendees or [])
    ids = {getattr(person, "pk", None) for person in people if isinstance(person, User)}
    if not 1 <= len(people) <= MAX_ATTENDEES or len(ids) != len(people) or None in ids:
        raise ValidationError(
            {"attendees": f"Choose 1 to {MAX_ATTENDEES} different staff members."}
        )
    # All gates, including the caller's, in the order used by staff administration.
    share_access([actor.pk, *ids])
    manager = _manager(actor)
    previous = None
    if record_id is not None:
        previous = _locked(record_id, expected_revision)
        reason = _text("reason", reason)
    roster = _roster(ids, job_titles, fields.get("kind"), previous)
    details = _details(**fields)
    if previous and all(getattr(previous, k) == v for k, v in details.items()):
        former = dict(previous.attendees.values_list("person_id", "job_title"))
        if former == {row.person_id: row.job_title for row in roster}:
            raise ValidationError("Change at least one training detail or attendee.")
    record = previous.record if previous else TrainingRecord.objects.create()
    revision = TrainingRevision.objects.create(
        record=record,
        number=previous.number + 1 if previous else 1,
        attendee_count=len(roster),
        recorded_by=manager,
        recorded_name=name_of(manager),
        reason=reason,
        **details,
    )
    for row in roster:
        row.revision = revision
    Attendance.objects.bulk_create(roster)
    record_event(
        actor=manager,
        action="training.corrected" if previous else "training.recorded",
        obj=record,
        before=_payload(previous) if previous else {},
        after=_payload(revision),
        reason=reason,
    )
    return revision


@transaction.atomic
def review_record(*, actor, record_id, expected_revision, note):
    manager = _manager(actor)
    latest = _locked(record_id, expected_revision)
    if latest.attendees.filter(person=manager).exists():
        raise PermissionDenied("An attendee cannot review this training record.")
    if hasattr(latest, "review"):
        raise ValidationError("This training record has already been reviewed.")
    before = _payload(latest)
    review = Review.objects.create(
        revision=latest, reviewer=manager, reviewer_name=name_of(manager), note=_text("note", note)
    )
    record_event(
        actor=manager,
        action="training.reviewed",
        obj=latest.record,
        before=before,
        after=_payload(latest),
        reason=review.note,
    )
    return latest
