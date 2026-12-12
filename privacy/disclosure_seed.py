"""A synthetic disclosure for the demonstration accounting request."""

from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from links.seed import seed_request_link

from .disclosure_services import record_disclosure


def seed_disclosures(ctx):
    if not ctx.fresh_demo or not ctx.created.get("privacy"):
        return
    ticket = ctx.created["privacy"]["accounting"]
    actor = User.objects.get(username="demo_supervisor")
    person, _ = seed_request_link(
        ticket,
        actor=actor,
        system_key="lis",
        record_type="patient",
        identifier="TEST-ACCOUNTING-4791",
    )
    ticket.refresh_from_db()
    record_disclosure(
        actor=actor,
        ticket_id=ticket.pk,
        expected_revision=ticket.revision,
        person_id=person.pk,
        link_revision=person.link.revision,
        disclosed_on=timezone.localdate() - timedelta(days=10),
        recipient="Example County Health Office",
        address="100 Example Road, Sample City",
        description="Report date and test category",
        purpose="Review of reporting practices",
    )
