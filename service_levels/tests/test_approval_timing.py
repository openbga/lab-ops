"""Separate decision deadlines, reminder schedules and an optional resolution pause."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import pytest
from django.core import mail
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from approvals.deadlines import due_at
from approvals.models import Attempt, Current, Reminder, Slot, State, Step
from approvals.reminders import notice_reminders
from core.models import AuditEvent
from desk.models import ServiceRequest
from jobs import outbox
from jobs.models import Notice, NotSentReason
from request_forms.models import RequestTemplate
from service_levels import hooks, services
from service_levels.models import BusinessCalendar, Holiday, ServiceTarget

from .test_clocks import H, clock_of

pytestmark = pytest.mark.django_db


@pytest.fixture
def step(category):
    template = RequestTemplate.objects.create(key="access", name="Access", category=category)
    return Step.objects.create(
        template=template,
        key="review",
        position=1,
        name="Desk review",
        instructions="Check the request.",
        target_hours=2,
        reminder_hours=1,
    )


@pytest.fixture
def ask(step, agent, admin):
    def activate(ticket):
        slot = Slot.objects.create(
            ticket=ticket,
            step=step,
            step_revision=1,
            position=step.position,
            key=step.key,
            name=step.name,
            instructions=step.instructions,
            conditions={},
            people_ids=[admin.pk],
            target_hours=step.target_hours,
            calendar=step.calendar,
            reminder_hours=step.reminder_hours,
        )
        asked = timezone.now()
        attempt = Attempt.objects.create(
            ticket=ticket,
            ticket_revision=ticket.revision,
            slot=slot,
            state=State.WAITING,
            actor=agent,
            asked_at=asked,
            due_at=due_at(asked, slot.target_hours, slot.calendar),
            people_ids=slot.people_ids,
            answer_ids=[],
        )
        return Current.objects.create(
            ticket=ticket, attempt=attempt, slot=slot, state=State.WAITING
        )

    return activate


def test_approval_calendar_uses_real_time_and_its_own_zone(admin, step):
    berlin = BusinessCalendar.objects.create(
        name="Review", timezone="Europe/Berlin", hours={"sun": [["00:00", "05:00"]]}
    )
    # The spring opening contains four elapsed hours and the fall opening contains six.
    spring = datetime(2026, 3, 28, 23, tzinfo=UTC)
    fall = datetime(2026, 10, 24, 22, tzinfo=UTC)
    with timezone.override("Pacific/Auckland"):
        assert due_at(spring, 4, berlin) == spring + 4 * H
        assert due_at(fall, 6, berlin) == fall + 6 * H
        assert due_at(spring, None, None) is None
        assert due_at(spring, 5, None) == spring + 5 * H
        Holiday.objects.create(calendar=berlin, date=date(2026, 4, 5), name="Example closure")
        assert due_at(spring, 5, berlin) == datetime(2026, 4, 11, 23, tzinfo=UTC)
    with pytest.raises(ValidationError, match="opening hours"):
        due_at(spring, 8760, berlin)
    step.calendar = berlin
    step.save()
    with pytest.raises(ValidationError, match="Active approval steps"):
        services.update_calendar(
            actor=admin,
            calendar_id=berlin.pk,
            expected_revision=1,
            reason="Retire",
            is_active=False,
        )


@pytest.mark.parametrize("status", ["waiting_client", "waiting_third_party"])
@pytest.mark.parametrize("approval_first", [True, False])
def test_overlapping_waits_pause_once(frozen, new_request, set_status, ask, status, approval_first):
    ServiceTarget.objects.create(
        name="Desk",
        first_response_minutes=60,
        resolution_minutes=300,
        pause_on_third_party=True,
        pause_on_approval=True,
    )
    start = frozen.now
    ticket = new_request()
    if not approval_first:
        ticket = set_status(ticket, status)
        frozen(start + H)
    waiting = ask(ticket)
    hooks.approval_changed(ticket)
    if approval_first:
        frozen(start + H)
        ticket = set_status(ticket, status)
    assert clock_of(ticket).paused_since == start
    frozen(start + 2 * H)
    if approval_first:
        waiting.state = State.APPROVED
        waiting.save()
        hooks.approval_changed(ticket)
    else:
        ticket = set_status(ticket, "open")
    assert clock_of(ticket).paused_since == start
    frozen(start + 3 * H)
    if approval_first:
        ticket = set_status(ticket, "open")
    else:
        waiting.state = State.APPROVED
        waiting.save()
        hooks.approval_changed(ticket)
    clock = clock_of(ticket)
    assert clock.paused_since is None and clock.paused_seconds == 3 * 3600
    assert clock.first_response_due_at == start + H
    assert clock.resolution_due_at == start + 8 * H
    assert waiting.attempt.due_at == waiting.attempt.asked_at + 2 * H


def test_only_a_real_priority_change_takes_a_new_target(frozen, new_request, ask, admin):
    target = services.create_target(actor=admin, name="Default", resolution_minutes=120)
    ticket = new_request(priority="normal")
    ask(ticket)
    services.update_target(
        actor=admin,
        target_id=target.pk,
        expected_revision=1,
        reason="New rule",
        pause_on_approval=True,
    )
    hooks.approval_changed(ticket, previous={"priority": "normal"})
    assert not clock_of(ticket).pause_on_approval and clock_of(ticket).paused_since is None
    ticket.priority = "high"
    ticket.save(update_fields=["priority"])
    hooks.approval_changed(ticket, previous={"priority": "normal"})
    assert clock_of(ticket).paused_since == frozen.now
    assert AuditEvent.objects.get(action="target.updated").after["pause_on_approval"] is True


def test_reminders_follow_attempt_and_coalesce_missed_intervals(
    frozen, new_request, ask, monkeypatch
):
    sent = []

    def enqueue(ticket, attempt, *, overdue):
        sent.append((attempt.pk, overdue))
        return 1

    monkeypatch.setattr("approvals.hooks.remind", enqueue)
    ticket = new_request()
    waiting = ask(ticket)
    attempt = waiting.attempt
    assert notice_reminders()["notices"] == 0
    assert notice_reminders(attempt.due_at)["reminders"] == 1
    assert sent == [(attempt.pk, False)]
    assert notice_reminders(attempt.due_at)["notices"] == 0
    assert notice_reminders(attempt.due_at + timedelta(microseconds=1))["escalations"] == 1
    assert notice_reminders(frozen.now + H * 8) == dict(reminders=1, escalations=0, notices=1)
    assert notice_reminders(frozen.now + H * 4)["notices"] == 0
    assert sent == [(attempt.pk, False), (attempt.pk, True), (attempt.pk, False)]
    assert set(Reminder.objects.values_list("period", flat=True)) == {0, 2, 8}
    assert AuditEvent.objects.filter(action="approval.escalated").count() == 1
    with pytest.raises(DatabaseError), transaction.atomic():
        Reminder.objects.update(period=3)
    waiting.state = State.WITHDRAWN
    waiting.save()
    assert notice_reminders(frozen.now + H * 9)["notices"] == 0
    assert ServiceRequest.objects.get(pk=ticket.pk).revision == ticket.revision


def test_busy_audience_rolls_back_both_occurrences(frozen, new_request, ask, monkeypatch):
    ask(new_request())
    now = frozen.now + 3 * H
    monkeypatch.setattr("approvals.hooks.remind", lambda *a, overdue: 1 if overdue else None)
    assert notice_reminders(now)["busy"] == 1
    assert not Reminder.objects.exists()
    assert not AuditEvent.objects.filter(action="approval.escalated").exists()
    monkeypatch.setattr("approvals.hooks.remind", lambda *a, overdue: 1)
    assert notice_reminders(now)["notices"] == 2


@pytest.mark.django_db(transaction=True)
def test_job_does_not_wait_for_a_ticket_under_decision(frozen, new_request, ask, monkeypatch):
    ticket = new_request()
    waiting = ask(ticket)
    monkeypatch.setattr("approvals.hooks.remind", lambda *a, overdue: 1)

    def run():
        try:
            return notice_reminders(frozen.now + 3 * H)
        finally:
            connection.close()

    with ThreadPoolExecutor(1) as pool, transaction.atomic():
        ServiceRequest.objects.select_for_update().get(pk=ticket.pk)
        assert pool.submit(run).result(timeout=5)["busy"] == 1
        waiting.state = State.APPROVED
        waiting.save()
    assert notice_reminders(frozen.now + 3 * H)["notices"] == 0
    assert not Reminder.objects.exists()


@pytest.fixture
def queued(frozen, new_request, ask, make_user, settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.PUBLIC_URL = "https://example.invalid"
    supervisor = make_user("duty", "supervisor")
    make_user("inactive", "supervisor", is_active=False)
    ticket = new_request()
    waiting = ask(ticket)
    frozen(frozen.now + 3 * H)
    assert notice_reminders() == {"reminders": 1, "escalations": 1, "notices": 3}
    assert notice_reminders()["notices"] == 0
    notices = Notice.objects.filter(topic="approvals.decision")
    assert notices.count() == 3
    for row in notices:
        assert row.data == {"attempt": waiting.attempt.pk}
        assert row.reference == ticket.number
    return waiting, supervisor, notices


def test_approval_outbox_uses_only_current_recipients_and_fixed_phrases(queued, admin):
    waiting, supervisor, notices = queued
    reminders = notices.filter(events=["approval_reminder"])
    escalations = notices.filter(events=["approval_overdue"])
    assert reminders.get().recipient == admin
    assert set(row.recipient for row in escalations) == {admin, supervisor}
    assert outbox.send_now(notices.values_list("pk", flat=True)) == {"sent": 3}
    assert len(mail.outbox) == 3
    for message in mail.outbox:
        assert waiting.ticket.number in message.body
        assert waiting.ticket.subject not in message.subject + message.body
        assert waiting.slot.instructions not in message.body


@pytest.mark.parametrize("changed", ["withdrawn", "ineligible"])
def test_retry_drops_old_approval_notices(queued, frozen, admin, changed, monkeypatch):
    waiting, supervisor, notices = queued
    ids = list(notices.values_list("pk", flat=True))
    with monkeypatch.context() as patch:
        patch.setattr("django.core.mail.EmailMessage.send", lambda self: 0)
        for notice_id in ids:
            assert outbox.attempt(notice_id) == "retrying"
    if changed == "withdrawn":
        waiting.state = State.WITHDRAWN
        waiting.save()
    else:
        admin.is_active = False
        admin.save(update_fields=["is_active"])
        supervisor.groups.clear()
    frozen(frozen.now + outbox.RETRY_DELAYS[0])
    assert outbox.send_now(ids) == {"not_sent": 3}
    assert notices.filter(not_sent_reason=NotSentReason.NO_LONGER_APPLIES).count() == 3
    assert mail.outbox == []


@pytest.mark.parametrize(("duration", "interval"), [(None, 1), (2, None), (None, None)])
def test_reminders_and_escalation_are_independent(
    frozen, new_request, ask, step, duration, interval
):
    step.target_hours = duration
    step.reminder_hours = interval
    ask(new_request())
    frozen(frozen.now + 3 * H)
    counts = notice_reminders()
    assert counts["escalations"] == int(bool(duration))
    assert counts["reminders"] == int(bool(interval))


@pytest.mark.django_db(transaction=True)
def test_concurrent_jobs_record_each_occurrence_once(frozen, new_request, ask, monkeypatch):
    from threading import Barrier

    from approvals import reminders
    from jobs.actor import system_account

    ticket = new_request()
    ask(ticket)
    system_account()
    frozen(frozen.now + 3 * H)
    both_selected = Barrier(2)
    notice = reminders._notice_attempt

    def simultaneous(*args):
        both_selected.wait(timeout=5)
        return notice(*args)

    monkeypatch.setattr(reminders, "_notice_attempt", simultaneous)

    def run():
        try:
            return notice_reminders()["notices"]
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(run) for _ in range(2)]
        assert sorted(job.result(timeout=10) for job in jobs) == [0, 2]
    assert Reminder.objects.count() == 2
    assert Notice.objects.filter(topic="approvals.decision").count() == 2


def test_rerequest_restarts_deadline_and_schedule_without_losing_prior_pause(
    frozen, step, agent, admin, team
):
    from approvals import workflow
    from request_forms.tests.test_values import staff_raise

    ServiceTarget.objects.create(
        name="Desk", first_response_minutes=60, resolution_minutes=240, pause_on_approval=True
    )
    step.people.add(admin)
    start = frozen.now
    ticket = staff_raise(agent, step.template, {}, channel="email")
    first = ticket.approval_attempts.get()
    assert clock_of(ticket).paused_since == first.asked_at == start
    frozen(start + 3 * H)
    assert notice_reminders()["escalations"] == 1
    ticket = workflow.decide(
        actor=admin,
        ticket=ticket,
        expected_revision=ticket.revision,
        attempt_id=first.pk,
        outcome="declined",
        reason="Check the access dates.",
    )
    clock = clock_of(ticket)
    assert clock.paused_since is None and clock.resolution_due_at == start + 7 * H
    assert clock.first_response_due_at == start + H
    frozen(start + 4 * H)
    ticket = workflow.ask_again(
        actor=admin,
        ticket=ticket,
        expected_revision=ticket.revision,
        attempt_id=first.pk,
        reason="Dates confirmed.",
    )
    current = ticket.approval_attempts.get(current__state=State.WAITING)
    assert current.due_at == start + 6 * H and first.due_at == start + 2 * H
    assert clock_of(ticket).paused_since == start + 4 * H
    assert notice_reminders()["notices"] == 0
    frozen(start + 7 * H)
    assert notice_reminders()["escalations"] == 1
    assert set(Reminder.objects.values_list("attempt_id", "period")) == {
        (first.pk, 0),
        (first.pk, 3),
        (current.pk, 0),
        (current.pk, 3),
    }
