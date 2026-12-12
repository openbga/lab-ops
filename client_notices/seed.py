"""Two example portal readers, one still to acknowledge the same service notice."""

from datetime import timedelta

from django.test import override_settings

from accounts.models import User
from jobs.outbox import DUMMY_BACKEND

from . import selectors, services


def seed_setup(ctx):
    """The story uses existing demonstration accounts and organizations."""


@override_settings(EMAIL_BACKEND=DUMMY_BACKEND)
def seed_records(ctx):
    if not ctx.fresh_demo or not ctx.created.get("requests"):
        return
    actor = User.objects.get(username="demo_admin")
    today = selectors.today()
    fields = {
        "title": "New service desk hours",
        "body": (
            "The Example service desk now opens at 8 am on weekdays. "
            "Please share the new opening time with anyone who calls us."
        ),
        "starts_on": today,
        "ends_on": today + timedelta(days=21),
        "client_ids": [ctx.created["clients"][code].pk for code in ("EXCLIN", "EXWATER")],
        "requires_acknowledgement": True,
    }
    review = services.preview(actor, **fields)
    notice = services.publish(actor, token=review.token, **fields)
    services.acknowledge(User.objects.get(username="demo_client_water"), notice)
    ctx.created["service_notice"] = notice
