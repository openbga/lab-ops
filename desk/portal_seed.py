"""The demonstration's automatic close date for resolved tickets on the portal home."""

from accounts.models import User
from jobs.actor import locked_settings
from jobs.services import update_settings

DEMO_AUTO_CLOSE_DAYS = 21


def seed_portal_home(ctx):
    """Set the automatic close period when creating the public demonstration."""
    if not ctx.fresh_demo:
        return
    row = locked_settings()
    if row.revision == 1 and row.close_resolved_after_days is None:
        update_settings(
            actor=User.objects.get(username="demo_admin"),
            expected_revision=row.revision,
            close_resolved_after_days=DEMO_AUTO_CLOSE_DAYS,
        )
