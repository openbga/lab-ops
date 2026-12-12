"""Synthetic staff and ticket work. Mail stays in Django's in-memory backend."""

# ruff: noqa: F811
from datetime import datetime, time, timedelta
from unittest.mock import patch

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts.acting import close_access
from core.models import AuditEvent, LabModule, UserPreference
from desk import notifications
from desk.tests.test_review_assignment_lock_order_verify3 import Held
from due.models import Reminder, ReminderPolicy
from due.reminders import TOPIC, notice_reminders
from jobs import outbox
from jobs.models import Notice, NotSentReason
from jobs.registry import JOBS_BY_NAME
from region_access.models import RegionPolicy
from request_forms.tests.conftest import (  # noqa: F401
    catalog,
    logistics,
    pickup,
    pickup_category,
)
from ticket_tasks.models import Task
from ticket_tasks.tests.conftest import (  # noqa: F401
    admin,
    agent,
    category,
    group,
    join,
    make_user,
    quality,
    ticket,
)
from ticket_tasks.tests.test_services import add, finish


@pytest.fixture
def task(admin, agent, ticket, quality, join, settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    join(agent, quality)
    return add(ticket, admin, quality, assignee=agent, due_date=timezone.localdate())


@pytest.fixture
def schedule(db):
    return ReminderPolicy.objects.create(ahead_days=3, repeat_days=2)


def notices():
    return Notice.objects.filter(topic=TOPIC)


def test_off_by_default(task, django_assert_num_queries):
    with django_assert_num_queries(1):
        assert JOBS_BY_NAME["due_reminders"].function()["notices"] == 0
    assert not notices().exists()


def test_latest_only_and_one_escalation(task, schedule, make_user):
    lead = make_user("lead", "supervisor")
    make_user("other", "supervisor")
    now = datetime.combine(task.due_date, time(12), timezone.get_default_timezone())

    def run(days):
        return notice_reminders(now + timedelta(days=days))

    assert run(-4)["notices"] == 0
    assert run(-3)["due_reminders"] == 1
    assert run(0)["notices"] == 0
    assert run(1) == {"due_reminders": 1, "due_escalations": 1, "notices": 2}
    assert run(2)["notices"] == 0
    assert run(10)["notices"] == 1
    assert run(10)["notices"] == 0
    assert sorted(Reminder.objects.filter(owner=task.assignee).values_list("day", flat=True)) == [
        0,
        1,
        9,
    ]
    assert notices().get(events=["due_overdue"]).recipient == lead
    assert AuditEvent.objects.filter(action="due.escalated").count() == 1
    assert AuditEvent.objects.filter(action="due.reminded").count() == 3


@pytest.mark.parametrize("withdraw", ["finished", "deactivated", "opt_out", "membership", "off"])
def test_recheck_before_sending(task, schedule, admin, agent, withdraw):
    assert notice_reminders()["notices"] == 1
    notice = notices().get()
    if withdraw == "finished":
        finish(task, admin, outcome="done", result="Checked")
    elif withdraw == "deactivated":
        agent.is_active = False
        agent.save()
    elif withdraw == "opt_out":
        UserPreference.objects.create(user=agent, key=notifications.OPT_OUT_KEY, value=False)
    elif withdraw == "membership":
        agent.team_memberships.all().delete()
    elif withdraw == "off":
        ReminderPolicy.objects.update(ahead_days=None, repeat_days=None)
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES


def test_email_has_only_a_sign_in_link_and_fixed_copy(task, schedule, agent):
    notice_reminders()
    notice = notices().get()
    assert not notice.data and notice.reference == "Due work"
    assert outbox.attempt(notice.pk) == "sent"
    sent = mail.outbox[-1]
    assert sent.to == [agent.email]
    assert notifications.sign_in_url(reverse("due:work")) in sent.body
    for private in (task.title, task.ticket.subject, task.ticket.number, agent.username):
        assert private not in sent.body + sent.subject


@pytest.mark.parametrize("revoke", [False, True])
def test_escalation_needs_current_oversight(task, schedule, admin, monkeypatch, revoke):
    now = datetime.combine(
        task.due_date + timedelta(days=1), time(12), timezone.get_default_timezone()
    )
    monkeypatch.setattr(timezone, "now", lambda: now)
    notice_reminders()
    escalation = notices().get(events=["due_overdue"])
    if revoke:
        RegionPolicy.objects.create(is_enabled=True)
        assert outbox.attempt(escalation.pk) == "not_sent"
    else:
        assert outbox.attempt(escalation.pk) == "sent"
        sent = mail.outbox[-1]
        assert sent.to == [admin.email]
        link = reverse("due:work", query={"scope": "oversight", "overdue": "1"})
        assert notifications.sign_in_url(link) in sent.body


def test_recorded_with_its_audit_event_or_not_at_all(task, schedule):
    with patch("due.reminders.record_event", side_effect=RuntimeError), pytest.raises(RuntimeError):
        notice_reminders()
    assert not notices().exists() and not Reminder.objects.exists()
    assert notice_reminders()["notices"] == 1


@pytest.mark.django_db(transaction=True)
def test_busy_work_and_access_retry_without_duplicates(task, schedule, agent):
    locked = Held(lambda: Task.objects.select_for_update().get(pk=task.pk))
    try:
        assert notice_reminders()["busy"] == 1
        assert not Reminder.objects.exists()
    finally:
        locked.release()
    assert notice_reminders()["notices"] == 1
    held = Held(lambda: close_access([agent.pk]))
    try:
        assert outbox.attempt(notices().get().pk) == "busy"
    finally:
        held.release()
    assert notices().get().attempts == 0
    assert notice_reminders()["notices"] == 0


def test_all_enabled_and_access_review_rechecked(schedule, admin, settings):
    from django.contrib.auth.models import Permission

    from accounts.roles import CAPABILITIES
    from audit_review.models import AccessReviewSchedule, AccessScope
    from core.modules import MODULES

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    for key in MODULES:
        LabModule.objects.update_or_create(key=key, defaults={"is_enabled": True})
    admin.user_permissions.add(*Permission.objects.filter(codename__in=CAPABILITIES))
    plan = AccessReviewSchedule.objects.create(
        scope=AccessScope.STAFF, interval_days=10, first_due=timezone.localdate()
    )
    assert notice_reminders()["due_reminders"] == 1
    assert Reminder.objects.get().kind == "access-review"
    plan.first_due += timedelta(days=2)
    plan.save()
    assert outbox.attempt(notices().get().pk) == "not_sent"
    assert notice_reminders()["due_reminders"] == 1
    admin.user_permissions.clear()
    assert outbox.attempt(notices().latest("pk").pk) == "not_sent"


def test_planned_work_counts_intervals_from_end(admin, schedule, quality, settings):
    from internal_audits.models import Audit

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    module = LabModule.objects.create(key="internal_audits", is_enabled=True)
    today = timezone.localdate()
    audit = Audit.objects.create(
        number="AUD-098765",
        title="Synthetic audit",
        team=quality,
        manager=admin,
        planned_from=today - timedelta(days=6),
        planned_to=today - timedelta(days=1),
        created_by=admin,
    )
    assert notice_reminders()["due_escalations"] == 1
    assert Reminder.objects.get(owner=admin).day == 1
    assert Reminder.objects.get(owner=None).deadline == audit.planned_to
    assert notice_reminders(timezone.now() + timedelta(days=1))["notices"] == 0
    module.is_enabled = False
    module.save()
    assert outbox.attempt(notices().get(events=["due_overdue"]).pk) == "not_sent"


def test_approvals_remain_on_their_own_schedule(pickup, admin, agent, schedule):
    from approvals.tests.test_runtime import step, waiting
    from request_forms.tests.test_values import staff_raise

    step(pickup, 1, admin, target_hours=3)
    request = staff_raise(agent, pickup, {"count": 1})
    assert notice_reminders(waiting(request).due_at + timedelta(days=2))["notices"] == 0
    assert not Reminder.objects.exists()


def test_multiple_batches_do_not_repeat_work(task, schedule, agent, admin):
    tasks = [task]
    for _ in range(4):
        tasks.append(
            add(tasks[-1].ticket, admin, task.team, assignee=agent, due_date=task.due_date)
        )
    with patch("due.reminders.BATCH", 2):
        assert notice_reminders()["notices"] == 5
        assert notice_reminders()["notices"] == 0
    assert set(Reminder.objects.values_list("identity", flat=True)) == {str(t.pk) for t in tasks}
