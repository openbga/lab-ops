"""Fresh demonstration with one run ready to sign and a result to follow up."""

from datetime import timedelta

from accounts.models import User
from core import modules
from core.models import LabModule
from desk.story import LEAD, MANAGER, TECH
from documents.services import laboratory_today

from . import records, schedule, services
from .models import ChecklistTemplate, Frequency, Outcome
from .onboarding import services as onboarding
from .onboarding.models import Purpose
from .selectors import MODULE


def seed_setup(ctx):
    if ctx.fresh_demo and not LabModule.objects.filter(key=MODULE).exists():
        modules.set_enabled(
            actor=User.objects.get(username="demo_admin"),
            key=MODULE,
            enabled=True,
            expected_revision=0,
            reason="The demonstration includes opening the dispatch desk.",
        )


def seed_records(ctx):
    if not ctx.fresh_demo or not modules.is_enabled(MODULE) or ChecklistTemplate.objects.exists():
        return
    owner = User.objects.get(username=TECH)
    template = services.create(
        actor=User.objects.get(username=LEAD),
        title="Dispatch desk opening",
        frequency=Frequency.DAILY,
        first_due_on=laboratory_today(),
        person=owner,
        items=["Confirm cover for the desk", "Check the callback queue"],
    )
    schedule.generate_runs()
    run = template.runs.earliest("due_on")
    records.record_result(
        actor=owner,
        run=run,
        expected_revision=run.revision,
        position=1,
        outcome=Outcome.FAILED,
        comment="The afternoon desk still needs cover.",
    )
    run.refresh_from_db()
    records.record_result(
        actor=owner,
        run=run,
        expected_revision=run.revision,
        position=2,
        outcome=Outcome.DONE,
        comment="All outstanding calls are assigned.",
    )
    client = ctx.created.get("clients", {}).get("EXCLIN")
    if client is not None:
        client.refresh_from_db()
        onboarding.start(
            actor=User.objects.get(username=MANAGER),
            client=client,
            expected_revision=client.revision,
            title="Set up client dispatch",
            purpose=Purpose.SETUP,
            labels=["Confirm the courier schedule", "Review portal accounts"],
            assignee=User.objects.get(username=LEAD),
            due_on=laboratory_today() + timedelta(days=5),
        )
