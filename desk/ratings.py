"""One optional portal rating per eligible resolution. No changes to the ticket or clocks."""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.acting import acting_change, try_hold_access
from accounts.models import User
from clients.models import Client, ClientSite
from core.audit import record_event
from jobs.actor import is_system_account
from jobs.locks import share_lock
from taxonomy.models import RequestCategory

from . import rating_settings, services
from .models import ServiceRequest, Status
from .portal_scope import portal_categories, portal_requests, portal_sites, raised_by
from .rating_models import Rating, RatingDecision, RatingInvitation, RatingSettings
from .selectors import locked_in_scope

SKIP = "skip"
STALE = "This question is no longer available for that resolution. No choice was saved."


def hold_scope(ticket):
    """After the portal ticket lock, before settling the staff or portal actor.
    Hold the category even if ratings were switched off while we waited."""
    enabled = rating_settings.hold_enabled()
    share_lock(RequestCategory, [ticket.category_id])
    if enabled:
        share_lock(Client, [ticket.client_id])
        if ticket.site_id:
            share_lock(ClientSite, [ticket.site_id])
    return enabled


def _eligible(actor, ticket):
    """A grantless requester can raise an own, organization-level ticket. A ticket
    for a site additionally requires a current grant covering that active site."""
    if actor.pk != ticket.created_by_id or not actor.client_id or is_system_account(actor):
        return False
    tickets = portal_requests(actor).filter(
        raised_by(actor),
        pk=ticket.pk,
        status=Status.RESOLVED,
        client__is_active=True,
        created_by__is_active=True,
        created_by__client_id=actor.client_id,
        site_id=ticket.site_id,
        category__in=portal_categories(),
    )
    if ticket.site_id:
        tickets = tickets.filter(site__in=portal_sites(actor))
    return tickets.exists()


def offer(ticket, resolution):
    """The status transition already holds rating scope and saved the portal resolution.
    Never wait on a second account gate while holding the ticket."""
    if not try_hold_access([ticket.created_by_id]):
        raise ValidationError("The requester's access is changing. Try resolving the ticket again.")
    requester = User.objects.get(pk=ticket.created_by_id)
    if _eligible(requester, ticket):
        RatingInvitation.objects.create(
            resolution=resolution, requester=requester, resolved_at=ticket.resolved_at
        )
        record_event(
            actor=resolution.author,
            action="request.rating_offered",
            obj=ticket,
            after={"resolution_id": resolution.pk},
        )


def _pending(actor, ticket):
    # Take the latest status event, including resolutions for which no
    # invitation was issued. A reply and re-resolution can share a timestamp.
    latest = ticket.entries.filter(event_action="status_changed").order_by("-pk").values("pk")[:1]
    return (
        RatingInvitation.objects.filter(
            requester=actor,
            resolution_id=latest,
            resolved_at=ticket.resolved_at,
            decision=None,
        )
        .values_list("pk", flat=True)
        .first()
    )


def pending_resolution(*, actor, ticket):
    """The portal page passes its own ticket and account from the same reading."""
    if (
        ticket.status == Status.RESOLVED
        and actor.pk == ticket.created_by_id
        and RatingSettings.objects.filter(enabled=True).exists()
        and _eligible(actor, ticket)
    ):
        return _pending(actor, ticket)
    return None


@acting_change
def decide(*, actor, ticket, resolution_id, choice):
    if not services.is_portal_account(actor):
        raise PermissionDenied
    ticket = locked_in_scope(portal_requests(actor).filter(raised_by(actor)), ticket.pk)
    enabled = hold_scope(ticket)
    actor = services.settle_portal(actor, ticket)
    if not enabled or ticket.status != Status.RESOLVED:
        raise ValidationError(STALE)
    if not _eligible(actor, ticket):
        raise ServiceRequest.DoesNotExist
    if type(resolution_id) is not int or _pending(actor, ticket) != resolution_id:
        raise ValidationError(STALE)
    if choice not in (*Rating.values, SKIP):
        raise ValidationError("Choose a service rating or skip the question.")
    decision = RatingDecision.objects.create(
        invitation_id=resolution_id, actor=actor, rating=None if choice == SKIP else choice
    )
    record_event(
        actor=actor,
        action="request.rating_skipped" if choice == SKIP else "request.service_rated",
        obj=ticket,
        after={"resolution_id": resolution_id},
    )
    return decision
