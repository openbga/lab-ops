"""Staff-only work records. The ticket lock orders entries, corrections and resolution."""

from datetime import date
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.utils import timezone

from accounts.acting import acting_change
from core.audit import record_event
from desk import services as desk
from desk.models import AuthorCapacity
from desk.permissions import is_supervisor
from jobs.actor import is_system_account
from locations.models import hold_locations
from locations.timezones import additional_laboratories

from . import policy
from .models import DAY_MINUTES, TimeEntry


def work_zone(ticket):
    """Use the same zone as the desk's calendar filters, independent of display settings."""
    if additional_laboratories().exists():
        return ticket.laboratory.effective_timezone
    return settings.TIME_ZONE


def today(ticket):
    return timezone.localdate(timezone=ZoneInfo(work_zone(ticket)))


def can_correct(actor, record):
    """For a current record in the reader's ordinary ticket scope."""
    return actor.pk == record.person_id or is_supervisor(actor)


def _lock(actor, ticket, expected_revision):
    ticket, actor = desk.locked_staff_request(actor, ticket.pk, hold_category=True)
    if type(expected_revision) is not int or ticket.revision != expected_revision:
        raise ValidationError(desk.STALE)
    return ticket, actor


def _append(*, actor, ticket, worked_on, minutes, work_note, entry=None, replaces=None, reason=""):
    if is_system_account(actor):
        raise PermissionDenied
    hold_locations()
    day = today(ticket)
    if entry is not None and worked_on is None:
        worked_on = day
    if type(worked_on) is not date or worked_on > day:
        raise ValidationError({"worked_on": "Enter a date on or before today."})
    minimum = 0 if replaces else 1
    if type(minutes) is not int or not minimum <= minutes <= DAY_MINUTES:
        raise ValidationError({"minutes": f"Enter whole minutes from {minimum} to {DAY_MINUTES}."})
    work_note = (work_note or "").strip()
    if replaces and (worked_on, minutes, work_note) == (
        replaces.worked_on,
        replaces.minutes,
        replaces.work_note,
    ):
        raise ValidationError("Change the date, minutes or work note before saving.")
    record = TimeEntry.objects.create(
        ticket=ticket,
        actor=actor,
        person_id=replaces.person_id if replaces else actor.pk,
        entry_id=replaces.entry_id if replaces else getattr(entry, "pk", None),
        worked_on=worked_on,
        minutes=minutes,
        work_note=work_note,
        replaces=replaces,
        reason=reason,
    )
    # Keep the private text, including the correction reason, on the staff record alone.
    record_event(
        actor=actor,
        obj=ticket,
        action="request.time_corrected" if replaces else "request.time_recorded",
        before={"time_entry_id": replaces.pk} if replaces else {},
        after={"time_entry_id": record.pk},
    )
    if entry is None:
        # Invalidate stale forms without changing the last update shown to clients.
        ticket.revision += 1
        ticket.save(update_fields=["revision"])
    return record


@acting_change
def record(*, actor, ticket, expected_revision, worked_on, minutes, work_note=""):
    ticket, actor = _lock(actor, ticket, expected_revision)
    return _append(
        actor=actor, ticket=ticket, worked_on=worked_on, minutes=minutes, work_note=work_note
    )


def record_with_entry(*, actor, ticket, entry, minutes, worked_on=None, work_note=""):
    """Only from desk.add_entry with the settled account, locked ticket and new entry."""
    if not connection.in_atomic_block:
        raise RuntimeError("Time must share the ticket entry's transaction.")
    if (
        entry.author_capacity != AuthorCapacity.LABORATORY
        or entry.author_id != actor.pk
        or entry.request_id != ticket.pk
    ):
        raise PermissionDenied
    return _append(
        actor=actor,
        ticket=ticket,
        entry=entry,
        worked_on=worked_on,
        minutes=minutes,
        work_note=work_note,
    )


@acting_change
def correct(
    *, actor, ticket, expected_revision, record_id, worked_on, minutes, reason, work_note=""
):
    ticket, actor = _lock(actor, ticket, expected_revision)
    previous = ticket.time_entries.get(pk=record_id)
    if not can_correct(actor, previous):
        raise PermissionDenied
    if hasattr(previous, "correction"):
        raise ValidationError("This time entry has already been corrected. Reload the ticket.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "Explain why you are correcting the time entry."})
    return _append(
        actor=actor,
        ticket=ticket,
        replaces=previous,
        worked_on=worked_on,
        minutes=minutes,
        work_note=work_note,
        reason=reason,
    )


def ensure_resolvable(ticket):
    """The caller holds the ticket. Hold the rule through the same status change."""
    policy.hold()
    if (
        policy.required(ticket)
        and not ticket.time_entries.filter(correction__isnull=True, minutes__gt=0).exists()
    ):
        raise ValidationError("Record time worked before resolving this ticket.")
