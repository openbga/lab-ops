"""Demonstration seed for requests (core.seeding): the story in desk/story.py, told once through
the audited services. Categories come from the taxonomy presets, teams from teams.seed, systems
from links.seed (all setups run before any records)."""

from accounts.models import User
from teams.models import Team

from . import oversight_seed, performance_seed, portal_seed
from .models import EntryKind
from .reply_templates import services as templates
from .story import tell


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
