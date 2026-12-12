"""Issue, review and stop recurring declarations under personnel access locks."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Value
from django.db.models.functions import Lower
from django.http import Http404
from django.utils import timezone

from accounts.models import User
from core import history
from core.audit import record_event
from training.personnel.services import hold_people
from training.services import _text

from .models import DeclarationAssignment, DeclarationReview

MAX_PEOPLE = 100


def _log(actor, assignment, action):
    # Keep all wording, responses, notes and reasons in private history.
    record_event(
        actor=actor,
        action=f"training.declaration_{action}",
        obj=assignment,
        before={"revision": assignment.revision - 1} if assignment.revision > 1 else {},
        after={"revision": assignment.revision},
    )


@transaction.atomic
@history.change
def assign(*, actor, people, title, statement, repeat_months, first_due_on):
    people = list(people or [])
    ids = {person.pk for person in people if isinstance(person, User)}
    if not 1 <= len(people) <= MAX_PEOPLE or len(ids) != len(people) or None in ids:
        raise ValidationError({"people": f"Choose 1 to {MAX_PEOPLE} different staff members."})
    actor, people, _ = hold_people(actor, ids)
    title = _text("title", title, 160)
    statement = _text("statement", statement, 4000)
    if type(repeat_months) is not int or not 1 <= repeat_months <= 1200:
        raise ValidationError({"repeat_months": "Enter 1 to 1200 whole months."})
    if type(first_due_on) is not date:
        raise ValidationError({"first_due_on": "Enter the first due date."})

    # Person locks serialize competing batches. Match the partial unique index.
    if (
        DeclarationAssignment.objects.filter(person_id__in=ids, stopped_at__isnull=True)
        .alias(title_key=Lower("title"))
        .filter(title_key=Lower(Value(title)))
        .exists()
    ):
        raise ValidationError(
            {"title": "A selected person already has an active declaration with this title."}
        )

    assignments = []
    for person in people:
        assignment = DeclarationAssignment.objects.create(
            person=person,
            created_by=actor,
            title=title,
            statement=statement,
            repeat_months=repeat_months,
            first_due_on=first_due_on,
            next_due_on=first_due_on,
        )
        history.track("staff_declaration", assignment, created=True)
        _log(actor, assignment, "assigned")
        assignments.append(assignment)
    return assignments


def lock_assignment(actor, assignment, expected_revision, *, manage=True):
    """Hold the current manager's or signer's access before locking the declaration."""
    actor, _, _ = hold_people(actor, [assignment.person_id], manage=manage, active=not manage)
    if not manage and actor.pk != assignment.person_id:
        raise PermissionDenied
    current = (
        DeclarationAssignment.objects.select_for_update()
        .filter(pk=assignment.pk, person_id=assignment.person_id)
        .first()
    )
    if current is None:
        raise Http404
    if type(expected_revision) is not int or expected_revision != current.revision:
        raise ValidationError("This declaration changed. Reload it and check the latest entry.")
    if not manage and current.stopped_at:
        raise ValidationError("This declaration has already stopped.")
    history.track("staff_declaration", current)
    return actor, current


def save_change(actor, assignment, action):
    """Complete a change to the locked assignment within the caller's history transaction."""
    assignment.revision += 1
    assignment.save(
        update_fields=["revision", "next_due_on", "stopped_at", "stopped_by", "stop_reason"]
    )
    _log(actor, assignment, action)


@transaction.atomic
@history.change
def stop(*, actor, assignment, expected_revision, reason):
    actor, current = lock_assignment(actor, assignment, expected_revision)
    if current.stopped_at:
        raise ValidationError("This declaration has already stopped.")
    current.stop_reason = _text("reason", reason)
    current.stopped_at = timezone.now()
    current.stopped_by = actor
    save_change(actor, current, "stopped")
    return current


@transaction.atomic
@history.change(reason_field="note")
def review(*, actor, assignment, response, expected_revision, note):
    from .signing import intact

    actor, current = lock_assignment(actor, assignment, expected_revision)
    if actor.pk == current.person_id:
        raise PermissionDenied
    entry = current.responses.select_related("sign_off", "review").filter(pk=response.pk).first()
    if entry is None:
        raise Http404
    if not entry.has_interest:
        raise ValidationError("This response has no disclosed interest to review.")
    if hasattr(entry, "review"):
        raise ValidationError("This disclosure has already been reviewed.")
    if not intact(entry):
        raise ValidationError("The signature could not be verified. Review is unavailable.")
    review = DeclarationReview.objects.create(
        response=entry, reviewed_by=actor, note=_text("note", note)
    )
    save_change(actor, current, "reviewed")
    return review
