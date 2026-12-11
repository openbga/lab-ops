"""Demonstration seed for requests (core.seeding): the story in desk/story.py, told once through
the audited services. Categories come from the taxonomy presets, teams from teams.seed, systems
from links.seed (all setups run before any records)."""

from . import oversight_seed, performance_seed, portal_seed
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
