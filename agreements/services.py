"""Record an agreement and its file versions, assignments and dated reviews together."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.acting import acting_change, try_hold_access
from accounts.models import User
from clients.permissions import require_client_manager
from core import history
from core.audit import record_event
from core.modules import lock_enabled
from documents.services import laboratory_today
from jobs.locks import share_lock

from . import evidence, selectors
from .history import FAMILY
from .models import Agreement, Outcome, Review
from .suppliers import check_revision, text


def _actor(actor):
    lock_enabled(selectors.MODULE)
    return selectors.staff(actor)


def _hold_reviewer(reviewer):
    # Account gates precede the organization lock, as in the client directory.
    if reviewer is None:
        return None
    if not isinstance(reviewer, User) or not reviewer.pk:
        raise ValidationError({"reviewer": "Choose a reviewer."})
    if not try_hold_access([reviewer.pk]):
        raise ValidationError({"reviewer": "Someone is editing this account. Try again."})
    share_lock(User, [reviewer.pk])
    return reviewer.pk


def _details(actor, client, title, starts_on, ends_on, reviewer_id, review_due_on, *, record=None):
    if type(starts_on) is not date:
        raise ValidationError({"starts_on": "Enter a start date."})
    if ends_on is not None and (type(ends_on) is not date or ends_on < starts_on):
        raise ValidationError({"ends_on": "Enter the start date or a later date."})
    if client is None:
        if reviewer_id is not None or review_due_on is not None:
            raise ValidationError("Only client agreements have a reviewer and a review date.")
    else:
        if not selectors.people(actor, client).filter(pk=reviewer_id).exists():
            raise ValidationError(
                {"reviewer": "Choose an active staff member who can read this organization."}
            )
        if type(review_due_on) is not date and not (
            review_due_on is None and record and record.reviews.exists()
        ):
            raise ValidationError({"review_due_on": "Enter a review due date."})
    return {
        "title": text("title", title, 160),
        "starts_on": starts_on,
        "ends_on": ends_on,
        "reviewer_id": reviewer_id,
        "review_due_on": review_due_on,
    }


def _log(actor, record, action):
    # Keep the title, review text and reasons in restricted record history.
    record_event(
        actor=actor,
        action=f"agreements.agreement_{action}",
        obj=record,
        before={"revision": record.revision - 1} if record.revision > 1 else {},
        after={"revision": record.revision},
    )
    return record


@acting_change
@history.change
def create(
    *,
    actor,
    client=None,
    supplier=None,
    expected_revision,
    title,
    starts_on,
    ends_on=None,
    reviewer=None,
    review_due_on=None,
    files,
):
    actor = _actor(actor)
    if (client is None) == (supplier is None):
        raise ValidationError("Choose one organization or one supplier.")
    reviewer_id = _hold_reviewer(reviewer)
    if client is not None:
        require_client_manager(actor)
        client = selectors.hold_client(actor, client.pk)
        check_revision(client, expected_revision)
        if not client.is_active:
            raise ValidationError("You can only add agreements to an active client organization.")
    else:
        supplier = selectors.hold_supplier(actor, supplier.pk)
        check_revision(supplier, expected_revision)
        if supplier.retired_at:
            raise ValidationError("You cannot add agreements to a retired supplier.")
    details = _details(actor, client, title, starts_on, ends_on, reviewer_id, review_due_on)
    upload = evidence._inspect(files)
    record = Agreement.objects.create(client=client, supplier=supplier, created_by=actor, **details)
    history.track(FAMILY, record, created=True)
    evidence._attach(actor, record, upload)
    return _log(actor, record, "created")


def _open(actor, agreement, expected_revision, *, for_review=False):
    record = selectors.locked_agreement(actor, agreement.pk)
    if for_review:
        if record.reviewer_id != actor.pk:
            raise PermissionDenied
    elif record.client_id:
        require_client_manager(actor)
    check_revision(record, expected_revision)
    if record.ended_at:
        raise ValidationError("This agreement has already ended.")
    history.track(FAMILY, record)
    return record


def _advance(record, **changes):
    for key, value in changes.items():
        setattr(record, key, value)
    record.revision += 1
    record.save(update_fields=[*changes, "revision"])


@acting_change
@history.change
def edit(
    *,
    actor,
    agreement,
    expected_revision,
    title,
    starts_on,
    ends_on=None,
    reviewer=None,
    review_due_on=None,
    reason,
    files=(),
):
    actor = _actor(actor)
    reviewer_id = _hold_reviewer(reviewer)
    record = _open(actor, agreement, expected_revision)
    text("reason", reason)
    details = _details(
        actor, record.client, title, starts_on, ends_on, reviewer_id, review_due_on, record=record
    )
    upload = evidence._inspect(files, agreement=record)
    if upload is None and all(getattr(record, key) == value for key, value in details.items()):
        raise ValidationError("Change at least one agreement detail or replace the file.")
    _advance(record, **details)
    if upload is not None:
        evidence._attach(actor, record, upload)
    return _log(actor, record, "edited")


@acting_change
@history.change(automatic_reason="Recorded an agreement review.")
def review(*, actor, agreement, expected_revision, reviewed_on, outcome, note, next_due_on=None):
    actor = _actor(actor)
    record = _open(actor, agreement, expected_revision, for_review=True)
    if type(reviewed_on) is not date or reviewed_on > laboratory_today():
        raise ValidationError({"reviewed_on": "Enter today or an earlier date."})
    if next_due_on is not None and (type(next_due_on) is not date or next_due_on <= reviewed_on):
        raise ValidationError({"next_due_on": "Enter a date after the review."})
    if outcome not in Outcome.values:
        raise ValidationError({"outcome": "Choose a review outcome."})
    note = text("note", note)
    _advance(record, review_due_on=next_due_on)
    Review.objects.create(
        agreement=record,
        file=record.files.latest("pk"),
        reviewed_by=actor,
        reviewed_on=reviewed_on,
        outcome=outcome,
        note=note,
        next_due_on=next_due_on,
    )
    return _log(actor, record, "reviewed")


@acting_change
@history.change
def end(*, actor, agreement, expected_revision, reason):
    actor = _actor(actor)
    record = _open(actor, agreement, expected_revision)
    _advance(record, ended_at=timezone.now(), ended_by=actor, end_reason=text("reason", reason))
    return _log(actor, record, "ended")
