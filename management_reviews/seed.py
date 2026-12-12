"""An example of minutes and one assigned follow-up in a fresh demonstration."""

from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from core import modules
from core.models import LabModule
from desk.story import LEAD, TECH

from . import services
from .models import Review
from .selectors import MODULE


def seed_setup(ctx):
    if ctx.fresh_demo and not LabModule.objects.filter(key=MODULE).exists():
        modules.set_enabled(
            actor=User.objects.get(username="demo_admin"),
            key=MODULE,
            enabled=True,
            expected_revision=0,
            reason="The demonstration includes a client service review.",
        )


def seed_records(ctx):
    if not ctx.fresh_demo or Review.objects.exists():
        return
    today = timezone.localdate(timezone.now(), timezone.get_default_timezone())
    previous = today.replace(day=1) - timedelta(days=1)
    lead = User.objects.get(username=LEAD)
    review = services.create_review(
        actor=lead,
        title="Example client service review",
        held_on=today,
        starts_on=previous.replace(day=1),
        ends_on=previous,
        participants="Service supervisor and dispatch coordinator",
        minutes=(
            "The team reviewed response times and discussed who updates the client directory "
            "at shift changes. The handover note currently names two different contacts."
        ),
        decisions="Keep one directory contact for each shift and check the handover next month.",
    )
    services.add_action(
        actor=lead,
        review=review,
        expected_revision=review.revision,
        description="Check the client directory handover",
        owner=User.objects.get(username=TECH),
        due_on=today + timedelta(days=8),
    )
