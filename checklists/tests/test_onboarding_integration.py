"""An open onboarding step follows its current client and assignee into Due."""

from datetime import timedelta

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from checklists.onboarding import services
from checklists.onboarding.models import Purpose, StepOutcome
from clients.models import Client
from due import sources
from due.models import Reminder, ReminderPolicy
from due.reminders import TOPIC, notice_reminders
from due.tests.links import assert_work_link
from jobs import outbox
from jobs.models import Notice, NotSentReason
from region_access.models import RegionPolicy
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.usefixtures("module_on")


@pytest.fixture
def customer(db):
    return Client.objects.create(name="Example offices")


@pytest.fixture
def manager(make_user):
    return make_user("contact", "account_manager")


def start(customer, manager, person, title="Dispatch setup"):
    return services.start(
        actor=manager,
        client=customer,
        expected_revision=customer.revision,
        title=title,
        purpose=Purpose.SETUP,
        labels=["Review client contacts", "Confirm the courier schedule"],
        assignee=person,
        due_on=timezone.localdate() - timedelta(days=1),
    )


def page(client, actor, customer):
    client.force_login(actor)
    row = client.get(reverse("clients:client-detail", args=[customer.pk]))
    assert row.status_code == 200
    return row.content.decode()


def step_numbers(actor, **scope):
    return {
        row["number"]
        for row in sources.items(sources.scope_for(actor, **scope), overdue=True)
        if row["kind"] == "onboarding-step"
    }


def test_newest_five_on_client_and_no_hint_of_other_checklists(
    client, customer, manager, tech, lead, module_on
):
    assert "No onboarding checklists" in page(client, manager, customer)
    assert "onboarding-heading" not in page(client, tech, customer)
    own = start(customer, manager, tech)
    newer = [start(customer, manager, lead, f"Desk {n}") for n in range(5)]
    body = page(client, manager, customer)
    all_runs = reverse("checklists:onboarding-list", args=[customer.pk])
    start_run = reverse("checklists:onboarding-start", args=[customer.pk])
    assert all_runs in body and start_run in body and "Onboarding (6)" in body
    assert own.number not in body and all(record.number in body for record in newer)
    mine = page(client, tech, customer)
    assert own.number in mine and "Onboarding (1)" in mine
    assert all_runs not in mine and start_run not in mine
    assert all(record.number not in mine for record in newer)
    customer.is_active = False
    customer.save()
    inactive = page(client, manager, customer)
    assert start_run not in inactive and newer[-1].number in inactive
    module_on.is_enabled = False
    module_on.save()
    assert "onboarding-heading" not in page(client, manager, customer)


def test_work_numbers_and_dates_track_progress(client, customer, manager, tech, lead, admin):
    run = start(customer, manager, tech)
    number = run.number
    team = Team.objects.create(slug="office", name="Office")
    TeamMembership.objects.create(team=team, user=tech)
    expected = {f"{number}-S1", f"{number}-S2"}
    assert step_numbers(tech) == expected
    assert step_numbers(manager) == step_numbers(lead, supervising=True) == set()
    assert step_numbers(admin, supervising=True) == step_numbers(admin, team=team) == expected
    client.force_login(tech)
    work = client.get(reverse("due:work"), {"kind": "onboarding-step"})
    link = reverse("checklists:onboarding-detail", args=[run.pk])
    assert work.status_code == 200
    for ref in expected:
        assert_work_link(work, link, ref)
    run = services.record(
        actor=tech,
        run=run,
        step=run.steps.get(position=1),
        outcome=StepOutcome.DONE,
        expected_revision=run.revision,
    )
    assert step_numbers(tech) == {f"{number}-S2"}
    assert "1 of 2" in page(client, manager, customer)
    services.cancel(
        actor=manager, run=run, expected_revision=run.revision, reason="Change postponed."
    )
    assert not step_numbers(tech)
    assert "Cancelled" in page(client, tech, customer)


@pytest.mark.parametrize("change", ["lost_client", "reassigned", "completed", "cancelled"])
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_reminder_delivery_rechecks_access_and_assignment(customer, manager, tech, admin, change):
    run = start(customer, manager, tech)
    step = run.steps.get(position=1)
    ReminderPolicy.objects.create(ahead_days=3, repeat_days=2)
    assert notice_reminders()["notices"] == 2
    assert notice_reminders()["notices"] == 0
    queued = Notice.objects.filter(topic=TOPIC)
    assert set(queued.values_list("recipient_id", flat=True)) == {tech.pk}
    marker = Reminder.objects.get(kind="onboarding-step", identity=str(step.pk))
    notice = queued.get(object_id=marker.pk)
    options = {"actor": manager, "run": run, "expected_revision": run.revision}
    if change == "lost_client":
        RegionPolicy.objects.create(is_enabled=True)
    elif change == "reassigned":
        services.assign(**options, step=step, assignee=admin, due_on=step.due_on, reason="Cover.")
        assert step_numbers(admin) == {f"{run.number}-S1"}
    elif change == "completed":
        services.record(**options, step=step, outcome=StepOutcome.DONE)
    else:
        services.cancel(**options, reason="Office closed.")
    assert f"{run.number}-S1" not in step_numbers(tech)
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
