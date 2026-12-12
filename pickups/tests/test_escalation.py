"""Missed office appointments and staff notices, including delayed runs and retries."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.db import connections, transaction
from django.utils import timezone

from accounts.acting import close_access
from accounts.models import User
from clients.models import Client, ClientSite
from core.models import AuditEvent, UserPreference
from desk import notifications
from desk.models import ServiceRequest, Status
from jobs import outbox
from jobs.actor import system_account
from jobs.models import Notice, NoticeStatus, NotSentReason
from locations.models import PerformingLaboratory, Region
from pickups import escalation
from pickups.escalation import escalate_missed
from pickups.models import Escalation, Occurrence, Outcome, PickupStatus, Schedule, Stop
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db
END = datetime(2026, 11, 16, 10, tzinfo=UTC)
BEFORE = END - timedelta(microseconds=1)
LATER = END + timedelta(hours=1)
NONE = {"missed": 0, "notices": 0}


@pytest.fixture(autouse=True)
def in_memory_mail(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.PUBLIC_URL = "https://office.example.invalid"


def staff(team, name, *, lead=False):
    user = User.objects.create_user(name, f"{name}@example.invalid")
    user.groups.add(Group.objects.get_or_create(name="client_services")[0])
    TeamMembership.objects.create(team=team, user=user, is_lead=lead)
    return user


@pytest.fixture
def pickup():
    team = Team.objects.create(slug="office", name="Office")
    owner = staff(team, "owner")
    client = Client.objects.create(name="Private organization")
    site = ClientSite.objects.create(client=client, name="Private site")
    group = RequestCategory.objects.create(key="office", name="Office")
    category = RequestCategory.objects.create(key="mail", name="Correspondence", parent=group)
    start = END - timedelta(hours=1)
    schedule = Schedule.objects.create(
        actor=owner,
        site=site,
        category=category,
        weekdays=[0],
        first_on=start.date(),
        starts_at=start.time(),
        ends_at=END.time(),
        time_zone="UTC",
        reason="Private scheduling note",
    )
    actor = system_account()
    ticket = ServiceRequest.objects.create(
        created_by=actor,
        number="REQ-000100",
        subject="Private office correspondence",
        channel="internal",
        category=category,
        client=client,
        site=site,
        team=team,
        assignee=owner,
    )
    return Occurrence.objects.create(
        actor=actor,
        schedule=schedule,
        ticket=ticket,
        service_date=start.date(),
        starts_at=start,
        ends_at=END,
    )


def decide(pickup, status, when):
    return Outcome.objects.create(
        occurrence=pickup,
        actor=pickup.schedule.actor,
        status=status,
        revision=pickup.outcomes.count() + 1,
        created_at=when,
        reason="Private decision note",
    )


def test_once_at_end_with_only_the_responsible_staff(pickup, django_capture_on_commit_callbacks):
    ticket = pickup.ticket
    owner = ticket.assignee
    lead = staff(ticket.team, "lead", lead=True)
    staff(ticket.team, "member")
    TeamMembership.objects.filter(user=owner).update(is_lead=True)
    assert escalate_missed(BEFORE) == NONE
    with django_capture_on_commit_callbacks(execute=True):
        assert escalate_missed(END) == {"missed": 1, "notices": 2}
        assert not mail.outbox
    assert escalate_missed(LATER) == NONE

    ticket.refresh_from_db()
    assert ticket.revision == 2 and ticket.status == Status.OPEN
    marker = pickup.escalation
    assert marker.created_at >= pickup.created_at and marker.recipient_count == 2
    event = AuditEvent.objects.get(action="request.pickup_missed")
    entry = ticket.entries.get(event_action="pickup_missed")
    assert event.object_id == str(ticket.pk)
    assert marker.actor == entry.author == event.actor == system_account()
    assert entry.event_data == event.after == {"occurrence_id": pickup.pk, "recipient_count": 2}
    assert {n.recipient for n in Notice.objects.all()} == {owner, lead}
    for notice in Notice.objects.all():
        assert notice.topic == "pickups.missed" and notice.events == ["pickup_missed"]
        assert notice.object_id == ticket.pk and notice.reference == ticket.number
        assert notice.data == {"occurrence_id": pickup.pk} and notice.status == NoticeStatus.SENT
    assert sorted(m.to[0] for m in mail.outbox) == sorted([owner.email, lead.email])
    for message in mail.outbox:
        assert ticket.number in message.subject
        assert notifications.PHRASES["pickup_missed"] in message.body
        assert "https://office.example.invalid/accounts/login/?next=" in message.body
        assert "Private" not in message.subject + message.body


@pytest.mark.parametrize("status", [PickupStatus.CANCELLED, PickupStatus.COLLECTED])
def test_timely_decision_prevents_escalation_until_corrected(pickup, status):
    decide(pickup, status, BEFORE)
    assert escalate_missed(LATER) == NONE
    decide(pickup, PickupStatus.PENDING, LATER)
    assert escalate_missed(LATER) == {"missed": 1, "notices": 1}
    decide(pickup, status, LATER)
    decide(pickup, PickupStatus.PENDING, LATER)
    assert escalate_missed(LATER) == NONE


@pytest.mark.parametrize("status", [PickupStatus.CANCELLED, PickupStatus.COLLECTED])
@pytest.mark.parametrize("decision", [END, LATER])
def test_late_decision_keeps_miss_but_suppresses_notice(pickup, status, decision):
    decide(pickup, status, decision)
    assert escalate_missed(LATER) == {"missed": 1, "notices": 0}
    assert pickup.escalation.recipient_count == 0
    assert not Notice.objects.exists()


def test_stopped_schedule_and_closed_ticket_do_not_cancel_a_pickup(pickup):
    Stop.objects.create(schedule=pickup.schedule, actor=pickup.schedule.actor, reason="Ended")
    ServiceRequest.objects.filter(pk=pickup.ticket_id).update(
        status=Status.CLOSED, resolved_at=BEFORE, closed_at=BEFORE
    )
    assert escalate_missed(END) == {"missed": 1, "notices": 1}
    assert outbox.attempt(Notice.objects.get().pk) == "sent"
    pickup.ticket.refresh_from_db()
    assert pickup.ticket.status == Status.CLOSED


def test_pickup_notices_use_the_original_ticket_location_after_a_team_moves(pickup):
    ticket = pickup.ticket
    owner = ticket.assignee
    lead = staff(ticket.team, "lead", lead=True)
    local = staff(ticket.team, "local", lead=True)
    second_team = Team.objects.create(slug="support", name="Support", laboratory=ticket.laboratory)
    TeamMembership.objects.create(team=second_team, user=local)
    north = Region.objects.create(name="North")
    south = Region.objects.create(name="South")
    RegionPolicy.objects.create(is_enabled=True)
    for user in (owner, lead):
        RegionGrant.objects.create(region=south, user=user, granted_by=lead)
    grant = RegionGrant.objects.create(region=north, user=owner, granted_by=lead)

    # A team may move after closure. The ticket retains its original laboratory and region.
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        status=Status.CLOSED, resolved_at=BEFORE, closed_at=BEFORE, region=north
    )
    other = PerformingLaboratory.objects.create(name="Coastal", code="COAST")
    Team.objects.filter(pk=ticket.team_id).update(laboratory=other)
    assert escalate_missed(END) == {"missed": 1, "notices": 2}
    assert {notice.recipient for notice in Notice.objects.all()} == {owner, local}

    RegionGrant.objects.filter(pk=grant.pk).update(revoked_at=timezone.now(), revoked_by=lead)
    notice = Notice.objects.get(recipient=owner)
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert outbox.attempt(Notice.objects.get(recipient=local).pk) == "sent"
    assert [message.to for message in mail.outbox] == [[local.email]]


def test_team_fallback_excludes_clients_and_opt_outs(pickup):
    ticket = pickup.ticket
    ServiceRequest.objects.filter(pk=ticket.pk).update(assignee=None)
    colleague = staff(ticket.team, "colleague")
    portal = User.objects.create_user("portal", "portal@example.invalid", client=ticket.client)
    TeamMembership.objects.create(team=ticket.team, user=portal)
    UserPreference.objects.create(user=ticket.assignee, key=notifications.OPT_OUT_KEY, value=False)
    assert escalate_missed(END) == {"missed": 1, "notices": 1}
    assert Notice.objects.get().recipient == colleague


def test_no_recipient_still_marks_once(pickup):
    User.objects.filter(pk=pickup.ticket.assignee_id).update(is_active=False)
    assert escalate_missed(END) == {"missed": 1, "notices": 0}
    assert pickup.escalation.recipient_count == 0
    assert escalate_missed(LATER) == NONE
    assert not Notice.objects.exists()


def test_email_off_never_sends_later(pickup, settings):
    settings.EMAIL_BACKEND = outbox.DUMMY_BACKEND
    assert escalate_missed(END) == {"missed": 1, "notices": 1}
    notice = Notice.objects.get()
    assert (
        notice.status == NoticeStatus.NOT_SENT and notice.not_sent_reason == NotSentReason.MAIL_OFF
    )
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    assert outbox.attempt(notice.pk) == "skipped"
    assert not mail.outbox


@pytest.mark.parametrize("change", ["decided", "assignee", "role", "opt_out", "inactive"])
def test_retry_uses_current_decision_responsibility_and_access(pickup, change):
    escalate_missed(END)
    notice = Notice.objects.get()
    with patch.object(mail.EmailMessage, "send", side_effect=ConnectionError):
        assert outbox.attempt(notice.pk) == "retrying"
    notice.refresh_from_db()
    user = notice.recipient
    if change == "decided":
        decide(pickup, PickupStatus.COLLECTED, LATER)
    elif change == "assignee":
        other = staff(pickup.ticket.team, "other")
        ServiceRequest.objects.filter(pk=pickup.ticket_id).update(assignee=other)
    elif change == "role":
        user.groups.clear()
    elif change == "opt_out":
        UserPreference.objects.create(user=user, key=notifications.OPT_OUT_KEY, value=False)
    else:
        User.objects.filter(pk=user.pk).update(is_active=False)
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert not mail.outbox


def test_notice_must_match_the_recorded_pickup_and_event(pickup):
    escalate_missed(END)
    notice = Notice.objects.get()
    for field, value in [
        ("topic", "desk.request"),
        ("events", ["assigned"]),
        ("data", {"occurrence_id": pickup.pk + 1}),
    ]:
        setattr(notice, field, value)
        assert escalation.prepare_notice(notice) is None
        notice.refresh_from_db()


def test_decision_between_discovery_and_lock_is_honoured(pickup):
    def get_actor(*, nowait):
        decide(pickup, PickupStatus.COLLECTED, LATER)
        return system_account(nowait=nowait)

    with patch.object(escalation, "system_account", get_actor):
        assert escalate_missed(END) == {"missed": 1, "notices": 0}
    assert not Notice.objects.exists()


def test_rollback_leaves_no_partial_record(pickup, django_capture_on_commit_callbacks):
    with (
        django_capture_on_commit_callbacks(execute=True),
        patch("desk.services._save", side_effect=RuntimeError("ticket update failed")),
        pytest.raises(RuntimeError, match="ticket update failed"),
    ):
        escalate_missed(END)
    assert not Escalation.objects.exists() and not Notice.objects.exists()
    assert not AuditEvent.objects.filter(action="request.pickup_missed").exists()
    assert not pickup.ticket.entries.exists() and not mail.outbox
    assert escalate_missed(LATER) == {"missed": 1, "notices": 1}


def independent(function, *args):
    try:
        return function(*args)
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
def test_concurrent_changes_defer_to_the_next_sweep(pickup):
    with ThreadPoolExecutor(max_workers=1) as worker:
        for row in (pickup.ticket, pickup, pickup.ticket.team):
            with transaction.atomic():
                type(row).objects.select_for_update().get(pk=row.pk)
                assert worker.submit(independent, escalate_missed, END).result(timeout=10) == {
                    **NONE,
                    "busy": 1,
                }
        user_id = pickup.ticket.assignee_id
        for hold, arg in [(close_access, [user_id]), (notifications.lock_notice_setting, user_id)]:
            with transaction.atomic():
                hold(arg)
                assert worker.submit(independent, escalate_missed, END).result(timeout=10) == {
                    **NONE,
                    "busy": 1,
                }
    assert not Escalation.objects.exists() and not Notice.objects.exists()
    assert escalate_missed(END) == {"missed": 1, "notices": 1}
    assert escalate_missed(LATER) == NONE


@pytest.mark.django_db(transaction=True)
def test_delivery_defers_while_recipient_turns_notices_off(pickup):
    with patch.object(outbox, "send_after_commit"):
        escalate_missed(END)
    notice = Notice.objects.get()
    with ThreadPoolExecutor(max_workers=1) as worker, transaction.atomic():
        notifications.lock_notice_setting(notice.recipient_id)
        UserPreference.objects.create(
            user=notice.recipient, key=notifications.OPT_OUT_KEY, value=False
        )
        assert worker.submit(independent, outbox.attempt, notice.pk).result(timeout=10) == "busy"
    notice.refresh_from_db()
    assert notice.attempts == 0 and notice.status == NoticeStatus.WAITING
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    assert not mail.outbox
