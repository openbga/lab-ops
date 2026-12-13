"""Demonstration seed for requests (core.seeding): the story in desk/story.py, told once through
the audited services. Categories come from the taxonomy presets, teams from teams.seed, systems
from links.seed (all setups run before any records)."""

from decimal import Decimal

from accounts.models import User
from teams.models import Team

from . import oversight_seed, performance_seed, portal_seed
from .fulfilment import staff_fulfilment
from .models import EntryKind
from .problem_reasons import services as reasons
from .reply_templates import services as templates
from .story import tell
from .supply_stock import record_count, stock_today, stock_token
from .tagging import services as tags


def seed_setup(ctx):
    """Nothing to configure: categories and teams come from their own apps."""


def seed_records(ctx):
    """The story's requests by key, for later seeds (nonconformance.seed) to use by identity."""
    ctx.created["requests"] = tell(day=ctx.day) or {}
    if ctx.created["requests"]:
        oversight_seed.seed()
        performance_seed.seed_records(ctx)
        portal_seed.seed_portal_home(ctx)
        if ctx.fresh_demo:
            _reply_templates()
            _ticket_tags(ctx.created["requests"]["missing-result"])
            _problem_reasons(ctx.created["requests"])
            _stock_example(ctx.created["requests"]["supplies-follow-up"])


def _problem_reasons(tickets):
    admin = User.objects.get(username="demo_admin")
    agent = User.objects.get(username="demo_client_services")
    for key, label in (
        ("recollection", "Follow-up requested"),
        ("requisition", "Missing provider information"),
    ):
        ticket = tickets[key]
        ticket.refresh_from_db()
        reason = reasons.create(actor=admin, category=ticket.category, name=label)
        reasons.set_problem_reason(
            actor=agent,
            ticket_id=ticket.pk,
            expected_revision=ticket.revision,
            problem_reason=reason,
        )


def _ticket_tags(ticket):
    admin = User.objects.get(username="demo_admin")
    tags.create(actor=admin, name="Callback requested")
    delivery = tags.create(actor=admin, name="Delivery issue")
    ticket.refresh_from_db()
    tags.set_tags(
        actor=User.objects.get(username="demo_client_services"),
        ticket_id=ticket.pk,
        expected_revision=ticket.revision,
        tags=[delivery],
        reason="The example organization is waiting for a missing delivery.",
    )


def _reply_templates():
    admin = User.objects.get(username="demo_admin")
    templates.create(
        actor=admin,
        name="Confirm receipt",
        kind=EntryKind.REPLY,
        text=(
            "Thank you for contacting {laboratory_name}. We received {ticket_number} "
            "for {client_name}. We will follow up in this ticket."
        ),
    )
    templates.create(
        actor=admin,
        name="Service desk handoff",
        kind=EntryKind.NOTE,
        team=Team.objects.get(slug="client-services"),
        text="Handing off {ticket_number}. Next step and person responsible: ",
    )


def _stock_example(ticket):
    # The established supply order pins the demonstration item and its performing laboratory.
    lead = User.objects.get(username="demo_admin")
    order = staff_fulfilment(actor=lead, request=ticket)
    item = ticket.filled_form.template.fields.get(key="items").catalog.items.get(
        pk=order.lines[0].item_id
    )
    record_count(
        actor=lead,
        team_id=ticket.team_id,
        item_id=item.pk,
        token=stock_token(ticket.team, item, None),
        counted_on=stock_today(ticket.laboratory),
        quantity=Decimal("3"),
        minimum=Decimal("4"),
    )
