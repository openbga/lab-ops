"""Synthetic privacy work for a fresh demonstration only."""

from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from core.modules import set_enabled
from desk.models import Channel, ContactChannel, ContactDirection, ContactOutcome, EntryKind
from desk.services import add_entry
from request_forms import definition
from request_forms.models import RequestTemplate
from request_forms.services import create_request_with_form
from taxonomy.services import load_presets

from . import services
from .disclosure_seed import seed_disclosures
from .incident_seed import seed_incidents
from .models import CheckKind, CheckMethod, RequestKind


def seed_setup(ctx):
    if not ctx.fresh_demo:
        return
    admin = User.objects.get(username="demo_admin")
    reason = "Example laboratory policy for the demonstration."
    set_enabled(actor=admin, key="privacy", enabled=True, expected_revision=0, reason=reason)
    load_presets(actor=admin, keys=["privacy"])
    for kind in RequestKind:
        services.set_period(actor=admin, kind=kind, days=12, expected_revision=0, reason=reason)
    services.add_method(actor=admin, kind=CheckKind.IDENTITY, name="Return call to number on file")
    services.add_method(
        actor=admin, kind=CheckKind.AUTHORITY, name="Representation checked on file"
    )


def _ticket(actor, kind, values):
    template = RequestTemplate.objects.get(key=f"privacy-{kind}")
    return create_request_with_form(
        actor=actor,
        template=template,
        expected_definition=definition.read(template).token,
        values=values,
        subject=f"Example request for {kind.label.lower()}",
        channel=Channel.PHONE,
        first_entry_kind=EntryKind.NOTE,
    )


def seed_records(ctx):
    if not ctx.fresh_demo or not ctx.created.get("requests"):
        return
    actor = User.objects.get(username="demo_supervisor")
    today = timezone.localdate()
    access = _ticket(actor, RequestKind.ACCESS, {"format": "Electronic copy"})
    accounting = _ticket(actor, RequestKind.ACCOUNTING, {"scope": "All disclosures"})
    ctx.created["privacy"] = {"access": access, "accounting": accounting}
    contact = add_entry(
        actor=actor,
        request=access,
        expected_revision=access.revision,
        kind=EntryKind.CONTACT,
        body="Confirmed the requested format.",
        contact={
            "channel": ContactChannel.PHONE,
            "direction": ContactDirection.TO_CLIENT,
            "outcome": ContactOutcome.SPOKE_WITH,
        },
    )
    access.refresh_from_db()
    for ticket in (access, accounting):
        services.register_request(
            actor=actor,
            ticket_id=ticket.pk,
            expected_revision=ticket.revision,
            received_on=today - timedelta(days=4),
            period_revision=1,
        )
        services.record_verification(
            actor=actor,
            ticket_id=ticket.pk,
            expected_revision=ticket.revision,
            contact_id=contact.pk if ticket == access else None,
            identity_id=CheckMethod.objects.get(kind=CheckKind.IDENTITY).pk,
            authority_id=CheckMethod.objects.get(kind=CheckKind.AUTHORITY).pk,
        )
    services.extend_request(
        actor=actor,
        ticket_id=accounting.pk,
        expected_revision=1,
        extended_to=today + timedelta(days=10),
        extension_reason="Check the archived log.",
    )
    services.decide_request(
        actor=actor,
        ticket_id=access.pk,
        expected_revision=1,
        decision="Approved the requested format.",
    )
    services.notify_request(
        actor=actor,
        ticket_id=access.pk,
        expected_revision=2,
        notified_on=today,
    )
    seed_disclosures(ctx)
    seed_incidents(ctx)
