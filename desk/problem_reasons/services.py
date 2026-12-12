"""Manage the staff vocabulary and record a single problem reason on a ticket."""

from unicodedata import normalize

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.acting import hold_actor
from accounts.directory import human_accounts, is_unrestricted_admin
from accounts.models import User
from core.audit import record_event, snapshot
from desk import services as desk
from desk.models import Status
from jobs.locks import share_lock

from .models import CATEGORY_KEYS, DUPLICATE, ProblemReason

STALE_REASON = "A problem reason changed. Reload the ticket and review the reasons before saving."


def _manager(actor):
    current = hold_actor(actor)
    if not is_unrestricted_admin(current):
        raise PermissionDenied
    return current


def _name(value):
    return " ".join(normalize("NFKC", value or "").split())


def _save(item, actor, action, *, before=None, reason=""):
    item.updated_by = actor
    # The same field error applies when two saves contend for the name.
    item.full_clean(validate_constraints=False)
    try:
        item.save()
    except IntegrityError as error:
        if error.__cause__.diag.constraint_name == "desk_problem_reason_name":
            raise ValidationError({"name": DUPLICATE}) from error
        raise
    record_event(
        actor=actor, obj=item, action=action, before=before, after=snapshot(item), reason=reason
    )
    return item


@transaction.atomic
def create(*, actor, name, category):
    actor = _manager(actor)
    if category is not None:
        category = desk._check_category(category, portal=False)
    if category is None or category.key not in CATEGORY_KEYS:
        raise ValidationError({"category": "Choose a category that uses problem reasons."})
    item = ProblemReason(category=category, name=_name(name))
    return _save(item, actor, "desk.problem_reason_created")


def _change(problem_reason_id, expected_revision):
    item = ProblemReason.objects.select_for_update().get(pk=problem_reason_id)
    if item.retired_at:
        raise ValidationError("This problem reason is retired.")
    if type(expected_revision) is not int or expected_revision != item.revision:
        raise ValidationError("This problem reason changed. Reload and review it before saving.")
    before = snapshot(item)
    item.revision += 1
    return item, before


@transaction.atomic
def update(*, actor, problem_reason_id, expected_revision, name, reason):
    actor = _manager(actor)
    item, before = _change(problem_reason_id, expected_revision)
    item.name = _name(name)
    if item.name == before["name"]:
        raise ValidationError({"name": "Change the name before saving."})
    return _save(
        item, actor, "desk.problem_reason_changed", before=before, reason=desk._reason(reason)
    )


@transaction.atomic
def retire(*, actor, problem_reason_id, expected_revision, reason):
    actor = _manager(actor)
    item, before = _change(problem_reason_id, expected_revision)
    item.retired_at = timezone.now()
    return _save(
        item, actor, "desk.problem_reason_retired", before=before, reason=desk._reason(reason)
    )


def applied_version(problem_reason):
    """Keep the revision the editor saw even when removing the previous selection."""
    return f"{problem_reason.pk}:{problem_reason.revision}" if problem_reason else "none"


def _selection(item):
    return {
        "problem_reason_id": item.pk if item else None,
        "problem_reason_name": item.name if item else "",
    }


def _apply_locked(ticket, actor, selected, reason, original_problem_reason):
    """The caller holds the ticket and category, and saves the ticket once after this change."""
    if not human_accounts(User.objects.filter(pk=actor.pk)).exists():
        raise PermissionDenied
    if selected is not None and (
        not isinstance(selected, ProblemReason)
        or type(selected.pk) is not int
        or type(selected.revision) is not int
    ):
        raise ValidationError({"problem_reason": STALE_REASON})
    old_id = ticket.problem_reason_id
    new_id = selected.pk if selected else None
    ids = share_lock(ProblemReason, [old_id, new_id])
    current = ProblemReason.objects.in_bulk(ids)
    old, new = current.get(old_id), current.get(new_id)
    if original_problem_reason is not None and original_problem_reason != applied_version(old):
        raise ValidationError(STALE_REASON)
    if selected is not None and (
        new is None
        or new.revision != selected.revision
        or new.retired_at
        or new.category_id != ticket.category_id
    ):
        raise ValidationError({"problem_reason": STALE_REASON})
    if old_id == new_id:
        raise ValidationError({"problem_reason": "Change the problem reason before saving."})
    reason = desk._reason(reason, required=old is not None)
    ticket.problem_reason = new
    desk._event(
        ticket,
        actor,
        "problem_reason_changed",
        old_problem_reason_id=old_id,
        problem_reason_id=new_id,
    )
    record_event(
        actor=actor,
        obj=ticket,
        action="request.problem_reason_changed",
        before=_selection(old),
        after=_selection(new),
        reason=reason,
    )


@transaction.atomic
def set_problem_reason(
    *, actor, ticket_id, expected_revision, problem_reason, reason="", original_problem_reason=None
):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    ticket, actor = desk.locked_staff_request(actor, ticket_id, hold_category=True)
    if type(expected_revision) is not int or expected_revision != ticket.revision:
        raise ValidationError(desk.STALE)
    if ticket.status == Status.CLOSED:
        raise ValidationError("A closed ticket cannot change.")
    if ticket.category.key not in CATEGORY_KEYS:
        raise ValidationError("This category does not use problem reasons.")
    _apply_locked(ticket, actor, problem_reason, reason, original_problem_reason)
    desk._save(ticket)
    return ticket
