"""Pickup decisions belong to an occurrence, independently of the ticket's status."""

from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef
from django.utils import timezone

from accounts.acting import acting_change
from desk import services
from desk.models import ServiceRequest
from jobs.actor import is_system_account

from .models import Occurrence, Outcome, PickupStatus


@dataclass(frozen=True)
class PickupSummary:
    service_date: date
    window: str
    status: PickupStatus
    missed: bool

    @property
    def label(self):
        if not self.missed:
            return self.status.label
        if self.status == PickupStatus.PENDING:
            return "Missed"
        return f"Missed · {self.status.label}"


@dataclass(frozen=True)
class StaffPickup:
    summary: PickupSummary
    recipient_count: int | None
    history: tuple[Outcome, ...]


def has_pickup():
    """Annotate ticket reads so unrelated pages need no extra queries."""
    return Exists(Occurrence.objects.filter(ticket_id=OuterRef("pk")))


def is_missed(occurrence, latest, now):
    """Only a current decision made before the deadline prevents a miss."""
    return now >= occurrence.ends_at and (
        latest is None
        or latest.status == PickupStatus.PENDING
        or latest.created_at >= occurrence.ends_at
    )


def _summary(occurrence, latest):
    zone = ZoneInfo(occurrence.schedule.time_zone)
    start = occurrence.starts_at.astimezone(zone)
    end = occurrence.ends_at.astimezone(zone)
    return PickupSummary(
        service_date=occurrence.service_date,
        window=f"{start:%H:%M}–{end:%H:%M} {zone}",
        status=PickupStatus(latest.status) if latest else PickupStatus.PENDING,
        missed=hasattr(occurrence, "escalation") or is_missed(occurrence, latest, timezone.now()),
    )


def pickup_summary(occurrence):
    """For the site's scoped list, with outcomes prefetched and escalation joined."""
    latest = max(occurrence.outcomes.all(), key=lambda row: row.revision, default=None)
    return _summary(occurrence, latest)


def _occurrence(ticket, *, staff):
    fields = ["service_date", "starts_at", "ends_at", "schedule__time_zone", "escalation__id"]
    if staff:
        fields.append("escalation__recipient_count")
    return (
        Occurrence.objects.select_related("schedule", "escalation")
        .only(*fields)
        .filter(ticket=ticket)
        .first()
    )


def latest_outcome(occurrence):
    return occurrence.outcomes.only("status", "created_at").order_by("-revision").first()


def portal_pickup(*, actor, ticket):
    if not getattr(ticket, "has_pickup", True):
        return None
    try:
        services.settle_portal(actor, ticket)
    except ServiceRequest.DoesNotExist:
        return None
    if occurrence := _occurrence(ticket, staff=False):
        return _summary(occurrence, latest_outcome(occurrence))
    return None


def staff_pickup(*, actor, ticket, history=False):
    if not getattr(ticket, "has_pickup", True):
        return None
    try:
        actor = services.settle(actor, ticket)
    except ServiceRequest.DoesNotExist:
        return None
    if is_system_account(actor):
        raise PermissionDenied
    occurrence = _occurrence(ticket, staff=True)
    if not occurrence:
        return None
    if history:
        rows = tuple(occurrence.outcomes.select_related("actor").order_by("revision"))
        latest = rows[-1] if rows else None
    else:
        rows = ()
        latest = latest_outcome(occurrence)
    escalation = getattr(occurrence, "escalation", None)
    return StaffPickup(
        _summary(occurrence, latest), escalation.recipient_count if escalation else None, rows
    )


@acting_change
def record_outcome(*, actor, ticket, status, reason, expected_revision):
    """Serialize with both escalation and ticket changes. Keep reasons on staff records."""
    ticket, actor = services.locked_staff_request(actor, ticket.pk)
    occurrence = Occurrence.objects.select_for_update().filter(ticket=ticket).first()
    actor = services.settle(actor, ticket, hold_category=True)
    if is_system_account(actor):
        raise PermissionDenied
    if not occurrence:
        raise ServiceRequest.DoesNotExist
    if type(expected_revision) is not int or expected_revision != ticket.revision:
        raise ValidationError(services.STALE, code="stale")
    if not isinstance(reason, str) or "\x00" in reason or not reason.strip():
        raise ValidationError({"reason": "Enter a reason in plain text."})
    reason = reason.strip()
    if len(reason) > 2000:
        raise ValidationError({"reason": "Use at most 2000 characters."})
    latest = occurrence.outcomes.order_by("-revision").first()
    previous = latest.status if latest else PickupStatus.PENDING
    if status not in PickupStatus.values or status == previous:
        raise ValidationError({"status": "Choose a different pickup outcome."})
    outcome = Outcome.objects.create(
        occurrence=occurrence,
        revision=latest.revision + 1 if latest else 1,
        actor=actor,
        status=status,
        reason=reason,
    )
    services.record_related_event(
        actor=actor,
        request=ticket,
        action="pickup_changed",
        occurrence_id=occurrence.pk,
        outcome_id=outcome.pk,
        old=previous,
        new=status,
    )
    return outcome
