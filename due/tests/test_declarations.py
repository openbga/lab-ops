"""Declaration deadlines and reminders follow current personnel access."""

from datetime import datetime, time, timedelta

import pytest
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from desk import notifications
from due.models import Reminder, ReminderPolicy
from due.reminders import TOPIC, notice_reminders
from due.tests.test_people import due
from jobs import outbox
from jobs.models import Notice, NotSentReason
from teams.models import TeamMembership
from training.declarations import services, signing
from training.personnel.services import set_supervisor
from training.tests import conftest as fixtures

admin = fixtures.admin
lead = fixtures.lead
make_user = fixtures.make_user
module_on = fixtures.module_on
quick_password_hasher = fixtures.quick_password_hasher
team = fixtures.team
tech = fixtures.tech

pytestmark = pytest.mark.usefixtures("module_on")
KEY = "staff-declaration"
TITLE = "Dispatch work interests"
STATEMENT = "I disclose interests that may affect my dispatch decisions."
DISCLOSURE = "I volunteer with the Example Service Association."


@pytest.fixture
def assignment(admin, tech, lead):
    set_supervisor(
        actor=admin, person=tech, expected_revision=0, supervisor=lead, reason="Dispatch coverage."
    )
    [record] = services.assign(
        actor=lead,
        people=[tech],
        title=TITLE,
        statement=STATEMENT,
        repeat_months=6,
        first_due_on=timezone.localdate(),
    )
    return record


@pytest.fixture
def schedule(db):
    return ReminderPolicy.objects.create(ahead_days=2, repeat_days=3)


def test_due_follows_current_supervisor_and_personnel_scope(
    assignment, admin, lead, tech, team, make_user
):
    other = make_user("other-supervisor", "supervisor")
    team_lead = make_user("team-lead", "technical")
    TeamMembership.objects.create(team=team, user=tech)
    TeamMembership.objects.create(team=team, user=team_lead, is_lead=True)
    day = assignment.next_due_on

    [own] = due(tech, KEY, day=day)
    assert own["number"] == assignment.number
    assert own["url"] == reverse("training:declarations:detail", args=[assignment.pk])
    assert own["deadline"] == day and not own["late"]
    assert due(tech, KEY, day=day - timedelta(days=1), overdue=True) == []
    assert due(tech, KEY, day=day + timedelta(days=1), overdue=True)[0]["late"]
    assert due(lead, KEY, day=day) == [own]
    assert due(lead, KEY, day=day, team=team) == [own]
    assert due(lead, KEY, day=day, supervising=True) == [own]
    assert due(admin, KEY, day=day) == []
    assert due(admin, KEY, day=day, supervising=True) == [own]
    assert due(other, KEY, day=day, supervising=True) == []
    assert due(team_lead, KEY, day=day, team=team) == []

    set_supervisor(
        actor=admin, person=tech, expected_revision=1, supervisor=other, reason="New supervisor."
    )
    assert due(lead, KEY, day=day) == due(lead, KEY, day=day, supervising=True) == []
    assert due(other, KEY, day=day, team=team) == [own]
    other.groups.add(tech.groups.get(name="technical"))
    other.groups.remove(other.groups.get(name="supervisor"))
    assert due(other, KEY, day=day) == []


def test_due_hides_inactive_staff_and_respects_training_switch(assignment, lead, tech, module_on):
    assert due(lead, KEY)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    assert due(lead, KEY) == []
    tech.is_active = True
    tech.save(update_fields=["is_active"])
    assert due(lead, KEY)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    assert due(lead, KEY) == []


def test_only_assignee_receives_reminders_even_when_overdue(
    assignment, schedule, tech, monkeypatch
):
    assert notice_reminders() == {"due_reminders": 1, "due_escalations": 0, "notices": 1}
    now = datetime.combine(
        assignment.next_due_on + timedelta(days=1), time(12), timezone.get_default_timezone()
    )
    monkeypatch.setattr(timezone, "now", lambda: now)
    assert notice_reminders() == {"due_reminders": 1, "due_escalations": 0, "notices": 1}
    assert notice_reminders()["notices"] == 0
    assert set(Reminder.objects.filter(kind=KEY).values_list("owner_id", "day")) == {
        (tech.pk, 0),
        (tech.pk, 1),
    }
    notices = Notice.objects.filter(topic=TOPIC)
    assert list(notices.values_list("recipient_id", flat=True)) == [tech.pk, tech.pk]


@pytest.mark.parametrize("change", ["stopped", "no_staff_role", "training_off"])
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_queued_reminder_rechecks_current_eligibility(
    assignment, schedule, lead, tech, module_on, change
):
    assert notice_reminders()["notices"] == 1
    notice = Notice.objects.get(topic=TOPIC)
    if change == "stopped":
        services.stop(
            actor=lead,
            assignment=assignment,
            expected_revision=assignment.revision,
            reason="Cycle ended.",
        )
    elif change == "no_staff_role":
        tech.groups.clear()
    else:
        module_on.is_enabled = False
        module_on.save(update_fields=["is_enabled"])
    assert due(lead, KEY) == []
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_signed_declaration_moves_deadline_and_due_keeps_details_private(
    assignment, schedule, tech, client, monkeypatch
):
    assert notice_reminders()["notices"] == 1
    notice = Notice.objects.get(topic=TOPIC)
    signed = signing.sign(
        actor=tech,
        assignment=assignment,
        expected_revision=assignment.revision,
        shown_digest=signing.preview(assignment, tech)["digest"],
        proof=None,
        has_interest=True,
        disclosure=DISCLOSURE,
    )
    assert signed.next_due_on > assignment.first_due_on
    assert outbox.attempt(notice.pk) == "not_sent"

    client.force_login(tech)
    response = client.get(reverse("due:work"), {"kind": KEY})
    assert response.status_code == 200
    [item] = response.context["items"]
    assert item["deadline"] == signed.next_due_on
    assert item["label"] == "Staff declaration"
    html = response.content.decode()
    for private in (TITLE, STATEMENT, DISCLOSURE):
        assert private not in html

    now = datetime.combine(signed.next_due_on, time(12), timezone.get_default_timezone())
    monkeypatch.setattr(timezone, "now", lambda: now)
    assert notice_reminders()["notices"] == 1
    renewal = Notice.objects.filter(topic=TOPIC).latest("pk")
    assert renewal.reference == "Due work" and not renewal.data
    assert outbox.attempt(renewal.pk) == "sent"
    [message] = mail.outbox
    assert message.to == [tech.email]
    assert notifications.sign_in_url(reverse("due:work")) in message.body
    for private in (TITLE, STATEMENT, DISCLOSURE, assignment.number):
        assert private not in message.subject + message.body
