"""An example on a newly seeded ticket, with no real records or identifiers."""

from django.utils import timezone

from accounts.models import User
from links.models import ExternalSystem

from .incident_services import record_incident


def seed_incidents(ctx):
    if not ctx.fresh_demo or not ctx.created.get("privacy"):
        return
    ticket = ctx.created["privacy"]["access"]
    ticket.refresh_from_db()
    today = timezone.localdate()
    return record_incident(
        actor=User.objects.get(username="demo_supervisor"),
        ticket_id=ticket.pk,
        ticket_revision=ticket.revision,
        system_ids=[ExternalSystem.objects.get(key="lis").pk],
        details={
            "description": "A test envelope went to the wrong desk during a training exercise.",
            "discovery": "The receiving desk called the exercise coordinator.",
            "discovered_on": today,
            "containment": "The coordinator recovered the sealed envelope.",
            "contained_on": today,
        },
    )
