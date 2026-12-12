"""Work for the demonstration Technical team and its lead, demo_technical."""

from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from clients.models import Client
from locations.models import locations_enabled
from taxonomy.models import RequestCategory
from teams.models import Team

from . import services
from .models import Channel, ContactChannel, ContactDirection, ContactOutcome, EntryKind
from .story import TECH, happened_at


def seed():
    """Run only with a newly created story. Log each ticket at its original time."""
    now = timezone.now()
    technician = User.objects.get(username=TECH)
    team = None if locations_enabled() else Team.objects.get(slug="technical")
    client = Client.objects.get(account_number="EXGEN")
    for age, category, assigned, subject, body in (
        (
            timedelta(days=32),
            "complaint",
            True,
            "Delayed temperature log review",
            "The receiving office complained about the delay in checking its log.",
        ),
        (
            timedelta(days=10),
            "missing-result",
            False,
            "Report absent from the archive",
            "The caller could not find the final report in the archive.",
        ),
        (
            timedelta(days=3),
            "corrected-report",
            True,
            "Correction missing from the exported report",
            "The receiving system shows the original heading after correction.",
        ),
        (
            timedelta(minutes=52),
            "pickup",
            False,
            "Pickup scanner offline",
            "The courier needs help with the barcode scanner at the collection point.",
        ),
    ):
        with happened_at(now - age):
            ticket = services.create_request(
                actor=technician,
                client=client,
                team=team,
                assignee=technician if team and assigned else None,
                category=RequestCategory.objects.get(key=category),
                subject=subject,
                channel=Channel.EMAIL,
                first_entry_kind=EntryKind.NOTE,
                first_entry_body=body,
            )
        if category == "complaint":
            services.add_entry(
                actor=technician,
                request=ticket,
                kind=EntryKind.CONTACT,
                body="The receiving office called for an update.",
                expected_revision=ticket.revision,
                contact={
                    "direction": ContactDirection.FROM_CLIENT,
                    "channel": ContactChannel.PHONE,
                    "with_whom": "Receiving office",
                    "outcome": ContactOutcome.SPOKE_WITH,
                },
            )
