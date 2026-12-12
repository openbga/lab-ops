"""Record meetings and follow-up actions under independent revision checks."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import acting_change, try_hold_access
from accounts.models import User
from core import history
from core.audit import record_event, snapshot
from core.modules import lock_enabled
from jobs.locks import share_lock

from .history import ACTION_FAMILY, REVIEW_FAMILY
from .models import Action, Review
from .selectors import MODULE, can_manage, owners, require_manager, staff


def _text(field, value, limit=2000):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError({field: "This field is required."})
    value = value.strip()
    if len(value) > limit or "\x00" in value:
        raise ValidationError({field: f"Enter valid text of up to {limit} characters."})
    return value


def _check_date(field, value):
    if type(value) is not date:
        raise ValidationError({field: "Enter a valid date."})


def _meeting(title, held_on, starts_on, ends_on, participants, minutes, decisions):
    _check_date("held_on", held_on)
    _check_date("starts_on", starts_on)
    _check_date("ends_on", ends_on)
    if held_on > timezone.localdate(timezone=timezone.get_default_timezone()):
        raise ValidationError({"held_on": "Enter today or an earlier date."})
    if starts_on > ends_on:
        raise ValidationError({"ends_on": "The period cannot end before it starts."})
    if ends_on > held_on:
        raise ValidationError({"ends_on": "The period cannot end after the meeting."})
    return {
        "title": _text("title", title, 160),
        "held_on": held_on,
        "starts_on": starts_on,
        "ends_on": ends_on,
        "participants": _text("participants", participants),
        "minutes": _text("minutes", minutes, 12000),
        "decisions": _text("decisions", decisions, 8000),
    }


def _assignment(review, description, owner, due_on):
    _check_date("due_on", due_on)
    if due_on < review.held_on:
        raise ValidationError({"due_on": "The due date cannot be before the meeting."})
    pk = getattr(owner, "pk", None)
    if not try_hold_access([pk]):
        raise ValidationError({"owner": "Someone is editing this account. Try again."})
    share_lock(User, [pk])
    owner = owners().filter(pk=pk).first()
    if owner is None:
        raise ValidationError({"owner": "Choose an active staff member."})
    return {"description": _text("description", description), "owner": owner, "due_on": due_on}


def _check_revision(record, expected):
    if type(expected) is not int or record.revision != expected:
        raise ValidationError("This record changed after you opened it. Reload it before saving.")


def _lock_review(actor, review, expected):
    lock_enabled(MODULE)
    require_manager(actor)
    current = get_object_or_404(Review.objects.select_for_update(), pk=review.pk)
    actor = require_manager(actor)
    _check_revision(current, expected)
    return actor, current


def _lock_action(actor, action, expected, *, completing=False, assigning=False):
    lock_enabled(MODULE)
    authorize = staff if completing else require_manager
    actor = authorize(actor)
    actions = Action.objects.select_for_update()
    if assigning:
        # A date correction must serialize with changes to the meeting date.
        actions = actions.select_related("review")
    current = get_object_or_404(actions, pk=action.pk)
    actor = authorize(actor)
    if (
        completing
        and (current.owner_id != actor.pk or current.completed_at)
        and not can_manage(actor)
    ):
        raise PermissionDenied
    _check_revision(current, expected)
    if current.withdrawn_at or (current.completed_at and not completing):
        raise ValidationError("Only open actions can be changed.")
    return actor, current


def _created(actor, family, record):
    history.track(family, record, created=True)
    record_event(actor=actor, obj=record, action=f"{family}.created", after=snapshot(record))
    return record


def _change(actor, family, record, changes, reason, event="corrected"):
    reason = _text("reason", reason)
    if all(getattr(record, key) == value for key, value in changes.items()):
        raise ValidationError("Change at least one detail before saving.")
    history.track(family, record)
    before = snapshot(record)
    for key, value in changes.items():
        setattr(record, key, value)
    record.revision += 1
    record.save()
    record_event(
        actor=actor,
        obj=record,
        action=f"{family}.{event}",
        before=before,
        after=snapshot(record),
        reason=reason,
    )
    return record


@acting_change
@history.change
def create_review(*, actor, title, held_on, starts_on, ends_on, participants, minutes, decisions):
    lock_enabled(MODULE)
    actor = require_manager(actor)
    details = _meeting(title, held_on, starts_on, ends_on, participants, minutes, decisions)
    return _created(actor, REVIEW_FAMILY, Review.objects.create(created_by=actor, **details))


@acting_change
@history.change
def update_review(
    *,
    actor,
    review,
    expected_revision,
    title,
    held_on,
    starts_on,
    ends_on,
    participants,
    minutes,
    decisions,
    reason,
):
    actor, review = _lock_review(actor, review, expected_revision)
    details = _meeting(title, held_on, starts_on, ends_on, participants, minutes, decisions)
    if held_on > review.held_on and review.actions.filter(due_on__lt=held_on).exists():
        raise ValidationError({"held_on": "An action falls due before this meeting date."})
    return _change(actor, REVIEW_FAMILY, review, details, reason)


@acting_change
@history.change
def add_action(*, actor, review, expected_revision, description, owner, due_on):
    actor, review = _lock_review(actor, review, expected_revision)
    details = _assignment(review, description, owner, due_on)
    action = Action.objects.create(created_by=actor, review=review, **details)
    return _created(actor, ACTION_FAMILY, action)


@acting_change
@history.change
def update_action(*, actor, action, expected_revision, description, owner, due_on, reason):
    actor, action = _lock_action(actor, action, expected_revision, assigning=True)
    details = _assignment(action.review, description, owner, due_on)
    return _change(actor, ACTION_FAMILY, action, details, reason)


@acting_change
@history.change
def complete_action(*, actor, action, expected_revision, outcome, reason=""):
    actor, action = _lock_action(actor, action, expected_revision, completing=True)
    changes = {"outcome": _text("outcome", outcome)}
    if action.completed_at:
        return _change(actor, ACTION_FAMILY, action, changes, reason, "outcome_corrected")
    changes.update(completed_at=timezone.now(), completed_by=actor)
    return _change(actor, ACTION_FAMILY, action, changes, reason or changes["outcome"], "completed")


@acting_change
@history.change
def withdraw_action(*, actor, action, expected_revision, reason):
    actor, action = _lock_action(actor, action, expected_revision)
    changes = {
        "withdrawn_at": timezone.now(),
        "withdrawn_by": actor,
        "withdrawal_reason": _text("reason", reason),
    }
    return _change(actor, ACTION_FAMILY, action, changes, reason, "withdrawn")
