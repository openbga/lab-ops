"""Internal ticket intake for the scheduled jobs account and a locked pickup schedule."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection

from jobs.actor import system_account_id
from locations.models import hold_locations, region_for_country
from pickups.services import eligible_categories

from . import services
from .models import AuthorCapacity, Channel, EntryKind, ServiceRequest


class Unavailable(Exception):
    """The current directory, category or team no longer allows this intake."""


def _open(*, actor, schedule, service_date):
    """The worker holds the schedule until this ticket and its occurrence commit together."""
    if not getattr(actor, "pk", None) or actor.pk != system_account_id():
        raise PermissionDenied
    if not connection.in_atomic_block:
        raise RuntimeError("A pickup ticket needs its occurrence transaction.")
    site = schedule.site
    try:
        category = services._check_category(schedule.category, portal=False)
        if not eligible_categories().filter(pk=category.pk).exists():
            raise Unavailable
        country = services._intake_country(site.client, site, None, "")
        hold_locations()
        team, _ = services._team_and_assignee(None, None, category)
    except ValidationError as exc:
        raise Unavailable from exc

    ticket = ServiceRequest(
        created_by=actor,
        channel=Channel.INTERNAL,
        subject=f"Standing pickup · {service_date.isoformat()}",
        client=site.client,
        site=site,
        category=category,
        priority=category.default_priority,
        country=country,
        region=region_for_country(country),
        team=team,
    )
    return services._open_ticket(
        ticket,
        creator=actor,
        first_entry_kind=EntryKind.NOTE,
        first_entry_body="Opened from a standing pickup schedule.",
        capacity=AuthorCapacity.LABORATORY,
    )
