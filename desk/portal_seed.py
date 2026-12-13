"""Automatic close dates and the service ratings example in a fresh demonstration."""

from accounts.models import User
from jobs.actor import locked_settings
from jobs.services import update_settings
from taxonomy.models import RequestCategory

from . import rating_settings, ratings, services
from .models import Channel, EntryKind, Status
from .rating_models import Rating

DEMO_AUTO_CLOSE_DAYS = 21


def seed_portal_home(ctx):
    if not ctx.fresh_demo:
        return
    admin = User.objects.get(username="demo_admin")
    row = locked_settings()
    if row.revision == 1 and row.close_resolved_after_days is None:
        update_settings(
            actor=admin,
            expected_revision=row.revision,
            close_resolved_after_days=DEMO_AUTO_CLOSE_DAYS,
        )
    _service_ratings(admin)


def _service_ratings(admin):
    """Two responses and a third resolution the clinic can still rate."""
    if rating_settings.current(admin).revision:
        return
    rating_settings.update(
        actor=admin,
        expected_revision=0,
        enabled=True,
        reason="Ask about service on the demonstration clinic's tickets.",
    )
    requester = User.objects.get(username="demo_client")
    site = requester.client.sites.get(code="MAIN")
    category = RequestCategory.objects.get(key="pickup")
    for place, rating in (
        ("front desk", Rating.SATISFIED),
        ("receiving office", Rating.NEUTRAL),
        ("courier desk", None),
    ):
        ticket = services.create_request(
            actor=requester,
            category=category,
            site=site,
            subject=f"Pickup at the {place}",
            first_entry_body=f"Please confirm pickup at the {place}.",
            channel=Channel.PORTAL,
            first_entry_kind=EntryKind.REPLY,
        )
        services.add_entry(
            actor=admin,
            request=ticket,
            expected_revision=ticket.revision,
            kind=EntryKind.REPLY,
            body=f"The courier confirmed pickup at the {place}.",
        )
        ticket.refresh_from_db()
        ticket = services.change_status(
            actor=admin,
            request=ticket,
            expected_revision=ticket.revision,
            status=Status.RESOLVED,
            summary="Pickup confirmed with the clinic.",
        )
        if rating:
            ratings.decide(
                actor=requester,
                ticket=ticket,
                resolution_id=ratings.pending_resolution(actor=requester, ticket=ticket),
                choice=rating,
            )
