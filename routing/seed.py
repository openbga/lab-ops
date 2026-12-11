"""Illustrative policy for a fresh synthetic demonstration, never for an existing desk."""

from accounts.models import User
from decision_tables.services import import_table, preview_import

from .models import Event
from .services import create_rule

REASON = "Show how Example Reference Laboratory handles portal pickups."


def seed_setup(ctx):
    """The examples refer to tickets created later in the story."""


def seed_records(ctx):
    tickets = ctx.created.get("requests", {})
    if not ctx.fresh_demo or not tickets:
        return
    admin = User.objects.get(username="demo_admin")
    west, routine = tickets["pickup-west"], tickets["pickup-routine"]
    data = {
        "actor": admin,
        "name": "Pickup teams and priorities",
        "content": (
            "form,team,set_priority\n"
            f"{routine.filled_form.template_id},{routine.team_id},\n"
            f"{west.filled_form.template_id},{west.team_id},high\n"
        ).encode(),
    }
    preview = preview_import(**data)
    published = import_table(
        **data, expected_version=preview.expected_version, digest=preview.digest, reason=REASON
    )
    conditions = {
        "all": [
            {"field": "channel", "op": "eq", "value": "portal"},
            {"field": "category", "op": "eq", "value": str(west.category_id)},
        ]
    }
    create_rule(
        actor=admin,
        reason=REASON,
        name="Route portal pickups",
        conditions=conditions,
        table=published.table,
    )
    create_rule(
        actor=admin,
        reason=REASON,
        name="Check new pickup instructions",
        event=Event.CLIENT_REPLY,
        conditions=conditions,
        note="Check the latest pickup instructions before confirming the route.",
    )
    create_rule(
        actor=admin,
        reason=REASON,
        name="Tell team leads about an unassigned pickup",
        event=Event.ELAPSED,
        conditions=conditions,
        timer={"state": "unassigned", "minutes": 240, "business": True},
        notify=["leads"],
    )
