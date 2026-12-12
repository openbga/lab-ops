"""Changes to staff tag definitions and the set of tags on a ticket."""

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

from .models import DUPLICATE, TicketTag, TicketTagAssignment

STALE_TAGS = "A tag changed. Reload the ticket and review the tags before saving."


def _manager(actor):
    current = hold_actor(actor)
    if not is_unrestricted_admin(current):
        raise PermissionDenied
    return current


def _name(value):
    return " ".join(normalize("NFKC", value or "").split())


def _save_tag(tag, actor, action, *, before=None, reason=""):
    tag.updated_by = actor
    # Let the unique index decide even for simultaneous saves, with one field error.
    tag.full_clean(validate_constraints=False)
    try:
        tag.save()
    except IntegrityError as error:
        if error.__cause__.diag.constraint_name == "desk_ticket_tag_name":
            raise ValidationError({"name": DUPLICATE}) from error
        raise
    record_event(
        actor=actor, obj=tag, action=action, before=before, after=snapshot(tag), reason=reason
    )
    return tag


@transaction.atomic
def create(*, actor, name):
    actor = _manager(actor)
    return _save_tag(TicketTag(name=_name(name)), actor, "desk.ticket_tag_created")


def _change(tag_id, expected_revision):
    tag = TicketTag.objects.select_for_update().get(pk=tag_id)
    if tag.retired_at:
        raise ValidationError("This tag is retired.")
    if type(expected_revision) is not int or expected_revision != tag.revision:
        raise ValidationError("This tag changed. Reload and review it before saving.")
    before = snapshot(tag)
    tag.revision += 1
    return tag, before


@transaction.atomic
def update(*, actor, tag_id, expected_revision, name, reason):
    actor = _manager(actor)
    tag, before = _change(tag_id, expected_revision)
    tag.name = _name(name)
    if tag.name == before["name"]:
        raise ValidationError({"name": "Change the name before saving."})
    return _save_tag(
        tag, actor, "desk.ticket_tag_changed", before=before, reason=desk._reason(reason)
    )


@transaction.atomic
def retire(*, actor, tag_id, expected_revision, reason):
    actor = _manager(actor)
    tag, before = _change(tag_id, expected_revision)
    tag.retired_at = timezone.now()
    return _save_tag(
        tag, actor, "desk.ticket_tag_retired", before=before, reason=desk._reason(reason)
    )


def _tag_snapshot(current, ids):
    # Keep the names seen at the time, even when the vocabulary changes later.
    return {"tags": [{"id": pk, "name": current[pk].name} for pk in sorted(ids)]}


def applied_versions(tags):
    """A cleared choice carries no value. Preserve its displayed revision separately."""
    return ",".join(sorted(f"{tag.pk}:{tag.revision}" for tag in tags)) or "none"


@transaction.atomic
def set_tags(*, actor, ticket_id, expected_revision, tags, reason, original_tags=None):
    actor = hold_actor(actor)
    if actor is None or not human_accounts(User.objects.filter(pk=actor.pk)).exists():
        raise PermissionDenied
    ticket, actor = desk.locked_staff_request(actor, ticket_id, hold_category=True)
    if type(expected_revision) is not int or expected_revision != ticket.revision:
        raise ValidationError(desk.STALE)
    if ticket.status == Status.CLOSED:
        raise ValidationError("A closed ticket cannot change.")
    reason = desk._reason(reason)
    selected = {tag.pk: tag.revision for tag in tags}
    previous = set(ticket.tag_assignments.values_list("tag_id", flat=True))
    added = selected.keys() - previous
    removed = previous - selected.keys()
    if not added and not removed:
        raise ValidationError({"tags": "Add or remove a tag before saving."})

    # Hold the names and retirement state through commit, after the ticket lock.
    ids = previous | selected.keys()
    share_lock(TicketTag, ids)
    current = TicketTag.objects.in_bulk(ids)
    if original_tags is not None and original_tags != applied_versions(
        current[pk] for pk in previous
    ):
        raise ValidationError({"tags": STALE_TAGS})
    if any(
        pk not in current or current[pk].revision != revision for pk, revision in selected.items()
    ) or any(current[pk].retired_at for pk in added):
        raise ValidationError({"tags": STALE_TAGS})
    ticket.tag_assignments.filter(tag_id__in=removed).delete()
    TicketTagAssignment.objects.bulk_create(
        TicketTagAssignment(ticket=ticket, tag_id=pk, added_by=actor) for pk in sorted(added)
    )
    desk._event(ticket, actor, "tags_changed", added=sorted(added), removed=sorted(removed))
    record_event(
        actor=actor,
        action="request.tags_changed",
        obj=ticket,
        before=_tag_snapshot(current, previous),
        after=_tag_snapshot(current, selected),
        reason=reason,
    )
    desk._save(ticket)
    return ticket
