"""The owner sees only the open review, and queued reminders follow its identity."""

# ruff: noqa: F811 - shared fixtures
from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from due.models import Reminder, ReminderPolicy
from due.reminders import TOPIC, notice_reminders
from due.sources import filter_choices, scope_for
from due.tests.test_quality import rows
from jobs import outbox
from jobs.models import Notice, NotSentReason
from nonconformance import risks
from nonconformance.selectors import laboratory_today
from nonconformance.tests.conftest import (  # noqa: F401
    agent,
    lead,
    make_user,
    module_on,
    quality_team,
    quick_password_hasher,
    tech,
)
from nonconformance.tests.test_service_risks import FRIDAY, details, retire, risk, trial  # noqa: F401
from teams.models import TeamMembership

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def test_only_the_current_review_in_personal_team_and_oversight(
    client, risk, lead, tech, agent, quality_team, module_on, settings
):
    settings.TIME_ZONE = "America/New_York"
    TeamMembership.objects.create(team=quality_team, user=agent, is_lead=True)
    membership = TeamMembership.objects.create(team=quality_team, user=tech)
    # Overdue starts after Friday ends in the laboratory time zone.
    before = datetime(2026, 12, 19, 4, 59, tzinfo=UTC)
    after = before + timedelta(minutes=1)
    assert not rows(tech, overdue=True, now=before)
    [item] = rows(tech, overdue=True, now=after)
    assert item["number"] == risk.number and item["deadline"] == FRIDAY and item["late"]
    assert not rows(lead) and not rows(agent)
    assert (
        rows(agent, team=quality_team, now=after)
        == rows(lead, supervising=True, now=after)
        == [item]
    )
    membership.delete()
    assert not rows(agent, team=quality_team)
    reviewed = trial(risk, tech)
    [current] = rows(tech)
    assert current["deadline"] == reviewed.review_on and current["identity"] != item["identity"]
    client.force_login(tech)
    due = reverse("due:work", query={"kind": "risk-review"})
    page = client.get(due)
    assert reverse("nonconformance:risk-detail", args=[risk.pk]) in page.text
    assert reviewed.review_on.isoformat() in page.text and FRIDAY.isoformat() not in page.text
    module_on.is_enabled = False
    module_on.save()
    assert "risk-review" not in filter_choices(scope_for(lead))
    assert not rows(tech) and not rows(lead, supervising=True)
    assert risk.number not in client.get(due).text
    module_on.is_enabled = True
    module_on.save()
    assert rows(tech) == [current]
    retire(reviewed, lead)
    assert not rows(tech) and not rows(lead, supervising=True)
    assert risk.number not in client.get(due).text


@pytest.mark.parametrize("change", ["reschedule", "retire", "off", "role"])
def test_pending_reminder_rechecks_the_review_and_recipient(
    change, details, lead, tech, module_on, settings
):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    today = laboratory_today()
    risk = risks.register_risk(actor=lead, **{**details, "first_review_on": today})
    assert notice_reminders()["notices"] == 0
    ReminderPolicy.objects.create(ahead_days=3, repeat_days=2)
    assert notice_reminders()["due_reminders"] == 1
    marker = Reminder.objects.get()
    assert marker.owner == tech and marker.kind == "risk-review"
    pending = Notice.objects.get(topic=TOPIC)
    assert notice_reminders()["notices"] == 0
    if change == "reschedule":
        later = trial(risk, tech, next_review_on=today + timedelta(days=8))
        assert notice_reminders()["notices"] == 0
        # A future decision can set a date that was used previously.
        trial(later, lead, next_review_on=today)
        assert notice_reminders()["due_reminders"] == 1
        assert Reminder.objects.exclude(pk=marker.pk).get().identity != marker.identity
    elif change == "retire":
        retire(risk, tech)
    elif change == "off":
        module_on.is_enabled = False
        module_on.save()
    else:
        tech.groups.clear()
    assert outbox.attempt(pending.pk) == "not_sent"
    pending.refresh_from_db()
    assert pending.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert notice_reminders()["notices"] == 0


def test_overdue_escalation_ends_when_the_risk_retires(lead, tech, details):
    ReminderPolicy.objects.create(ahead_days=0, repeat_days=2)
    yesterday = timezone.localdate(timezone=timezone.get_default_timezone()) - timedelta(days=1)
    risk = risks.register_risk(actor=lead, **{**details, "first_review_on": yesterday})
    assert notice_reminders() == {"due_reminders": 1, "due_escalations": 1, "notices": 2}
    assert Notice.objects.get(events=["due_overdue"]).recipient == lead
    retire(risk, tech)
    assert notice_reminders(timezone.now() + timedelta(days=4))["notices"] == 0
