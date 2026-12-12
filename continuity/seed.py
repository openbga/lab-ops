"""A limited service linked to the demo notice and an independent exercise."""

from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from core import modules
from core.models import LabModule
from desk.story import LEAD
from documents.services import laboratory_today

from . import services
from .models import Disruption, Exercise, Kind


def seed_setup(ctx):
    if ctx.fresh_demo and not LabModule.objects.filter(key="continuity").exists():
        modules.set_enabled(
            actor=User.objects.get(username="demo_admin"),
            key="continuity",
            enabled=True,
            expected_revision=0,
            reason="Show the example service log and continuity exercise.",
        )


def seed_records(ctx):
    if not ctx.fresh_demo or not modules.is_enabled("continuity"):
        return
    if Disruption.objects.exists() or Exercise.objects.exists():
        return
    lead = User.objects.get(username=LEAD)
    services.create(
        actor=lead,
        title="Reduced service desk hours",
        kind=Kind.LIMITED,
        started_at=timezone.now().replace(second=0, microsecond=0) - timedelta(hours=3),
        affected="Weekday phone cover before the new opening time.",
        actions="Posted the new opening time and updated the office hours message.",
        notice=ctx.created.get("service_notice"),
    )
    services.record_exercise(
        actor=lead,
        occurred_on=laboratory_today() - timedelta(days=7),
        scenario="Desk rota exercise",
        lessons="The backup rota was missing the contact for the afternoon shift.",
    )
