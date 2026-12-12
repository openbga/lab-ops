"""Dated checklist work follows individual and current team assignments."""

from datetime import timedelta

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from checklists import records, schedule, services, signing
from checklists.models import Frequency, Outcome
from checklists.tests import conftest as fixtures
from due import sources
from due.models import ReminderPolicy
from due.reminders import TOPIC, notice_reminders
from jobs import outbox
from jobs.models import Notice, NotSentReason
from teams.models import Team, TeamMembership

lead = fixtures.lead
tech = fixtures.tech
module_on = fixtures.module_on
make_user = fixtures.make_user
quick_password_hasher = fixtures.quick_password_hasher

pytestmark = pytest.mark.usefixtures("module_on")
KEY = "checklist-run"


@pytest.fixture
def team(db):
    return Team.objects.create(slug="dispatch", name="Dispatch")


def make_run(lead, *, person=None, team=None):
    template = services.create(
        actor=lead,
        title="Desk handover",
        first_due_on=timezone.localdate(),
        frequency=Frequency.WEEKLY,
        person=person,
        team=team,
        items=["Confirm cover"],
    )
    assert schedule.generate_runs()["created"] == 1
    return template.runs.get()


def work(user, *, overdue=False, **options):
    scope = sources.scope_for(user, **options)
    return [row for row in sources.items(scope, overdue=overdue) if row["kind"] == KEY]


def test_scoped_individual_and_team_work(lead, tech, team, make_user, module_on):
    other = make_user("other", "technical")
    membership = TeamMembership.objects.create(team=team, user=tech)
    TeamMembership.objects.create(team=team, user=other, is_lead=True)
    personal = make_run(lead, person=tech)
    shared = make_run(lead, team=team)
    [item] = work(other, team=team)
    assert item["number"] == shared.number
    assert item["deadline"] == shared.due_on and not item["late"]
    assert work(other) == [item]
    assert work(lead) == []
    both = {personal.number, shared.number}
    assert {row["number"] for row in work(lead, team=team)} == both
    assert {row["number"] for row in work(lead, supervising=True)} == both
    assert {row["number"] for row in work(tech)} == both
    assert work(tech, overdue=True) == []
    tomorrow = timezone.now() + timedelta(days=1)
    assert {row["number"] for row in work(tech, now=tomorrow, overdue=True)} == both
    choice = sources.filter_choices(sources.scope_for(tech))[KEY]
    assert choice.url(item["identity"], item["destination"]) == reverse(
        "checklists:detail", args=[shared.pk]
    )
    membership.delete()
    assert [row["number"] for row in work(tech)] == [personal.number]
    assert not choice.rows.filter(pk=shared.pk).exists()
    team.is_active = False
    team.save(update_fields=["is_active"])
    assert not work(other)
    module_on.is_enabled = False
    module_on.save()
    assert not work(tech) and not work(lead, supervising=True)


def test_retiring_leaves_existing_work_until_signed_or_cancelled(lead, tech):
    run = make_run(lead, person=tech)
    services.retire(
        actor=lead,
        template=run.template,
        expected_revision=run.template.revision,
        reason="New schedule.",
    )
    records.record_result(
        actor=tech,
        run=run,
        expected_revision=run.revision,
        position=1,
        outcome=Outcome.DONE,
    )
    assert work(tech)[0]["number"] == run.number
    run.refresh_from_db()
    signing.sign(
        actor=tech,
        run=run,
        expected_revision=run.revision,
        shown_digest=signing.preview(run, tech)["digest"],
        proof=None,
    )
    assert not work(tech)
    cancelled = make_run(lead, person=tech)
    records.cancel(
        actor=lead,
        run=cancelled,
        expected_revision=cancelled.revision,
        reason="The afternoon desk is closed.",
    )
    assert not work(tech) and not work(lead, supervising=True)


@pytest.mark.parametrize("change", ["cancelled", "team_off", "membership", "switch_off"])
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_delivery_rechecks_open_run_and_team(lead, tech, team, change, module_on):
    membership = TeamMembership.objects.create(team=team, user=tech)
    run = make_run(lead, team=team)
    ReminderPolicy.objects.create(ahead_days=3, repeat_days=2)
    assert notice_reminders()["notices"] == 1
    assert notice_reminders()["notices"] == 0
    notice = Notice.objects.get(topic=TOPIC, recipient=tech)
    if change == "cancelled":
        records.cancel(actor=lead, run=run, expected_revision=run.revision, reason="Desk closed.")
    elif change == "team_off":
        team.is_active = False
        team.save(update_fields=["is_active"])
    elif change == "membership":
        membership.delete()
    else:
        module_on.is_enabled = False
        module_on.save()
    assert not work(tech)
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
