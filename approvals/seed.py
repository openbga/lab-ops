"""Staff and client ticket approval examples in a fresh demonstration."""

from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from desk.models import Channel, EntryKind
from desk.story import happened_at
from request_forms import definition
from request_forms import services as forms
from request_forms.models import FieldKind
from taxonomy.models import RequestCategory
from teams.models import Team
from ticket_tasks import services as tasks

from . import client_workflow, workflow
from .models import Outcome, State
from .setup import save_step

REASON = "Demonstration of approval and task queues."


def seed_setup(ctx):
    """The example uses the accounts and configuration established by the story."""


def seed_records(ctx):
    if not ctx.fresh_demo or not ctx.created.get("requests"):
        return
    admin = User.objects.get(username="demo_admin")
    technician = User.objects.get(username="demo_technical")
    team = Team.objects.get(slug="technical")
    template = forms.create_template(
        actor=admin,
        key="example-training-account-change",
        name="Internal training account change",
        category=RequestCategory.objects.get(key="account-change"),
        offered_in_portal=False,
        reason=REASON,
    )
    quantity = forms.create_field(
        actor=admin,
        template_id=template.pk,
        key="accounts",
        label="Training accounts requested",
        kind=FieldKind.NUMBER,
        min_value=1,
        reason=REASON,
    )
    template.refresh_from_db()
    template = forms.update_template(
        actor=admin,
        template_id=template.pk,
        expected_revision=template.revision,
        reporting_field=quantity,
        reason=REASON,
    )
    save_step(
        actor=admin,
        template_id=template.pk,
        expected_revision=template.revision,
        key="review-training-access",
        name="Review training access",
        instructions="Confirm the access needed for the demonstration account.",
        position=1,
        people=[technician],
        target_hours=24,
        reason=REASON,
    )
    now = timezone.now()
    today = timezone.localdate(now, timezone.get_default_timezone())
    with happened_at(now - timedelta(days=2)):
        ticket = forms.create_request_with_form(
            actor=admin,
            template=template,
            expected_definition=definition.read(template).token,
            values={"accounts": 1},
            subject="Review the Example training account change",
            channel=Channel.PHONE,
            first_entry_kind=EntryKind.NOTE,
            team=team,
            assignee=technician,
        )
        tasks.add(
            actor=admin,
            ticket=ticket,
            expected_revision=ticket.revision,
            title="Check the training account settings",
            team=team,
            assignee=technician,
            due_date=today - timedelta(days=1),
        )

    # Keep the first decision waiting for the queue. A completed one illustrates the
    # totals and elapsed time in this month's reports.
    with happened_at(now - timedelta(minutes=45)):
        reviewed = forms.create_request_with_form(
            actor=admin,
            template=template,
            expected_definition=definition.read(template).token,
            values={"accounts": 3},
            subject="Training access for three example accounts",
            channel=Channel.PHONE,
            first_entry_kind=EntryKind.NOTE,
            team=team,
            assignee=technician,
        )
    workflow.decide(
        actor=technician,
        ticket=reviewed,
        expected_revision=reviewed.revision,
        attempt_id=reviewed.approval_attempts.get(current__state=State.WAITING).pk,
        outcome=Outcome.APPROVED,
    )

    delivery = ctx.created["requests"]["withdrawn-reply"]
    delivery.refresh_from_db()
    client_workflow.request_change(
        actor=delivery.created_by,
        ticket=delivery,
        expected_revision=delivery.revision,
        name="Confirm the report delivery change",
        instructions="May we send future reports to the Westside office?",
    )
