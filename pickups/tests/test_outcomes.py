"""Pickup decisions share the ticket lock, revision and scope."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.utils import timezone

from clients.models import Client, ClientSite
from core.models import AuditEvent
from desk import services, timeline
from desk.models import ServiceRequest, Status
from desk.tests.conftest import make_user as make_user
from desk.tests.test_contract import set_status
from jobs.actor import system_account
from pickups.models import Occurrence, Schedule
from pickups.outcomes import is_missed, record_outcome, staff_pickup
from taxonomy.models import RequestCategory
from teams.models import Team, TeamPolicy

pytestmark = pytest.mark.django_db
REASON = "Confirmed at the office desk."


@pytest.fixture
def pickup(make_user, settings, request):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    member = make_user("office_coordinator", "client_services")
    office = Client.objects.create(name="Office services")
    site = ClientSite.objects.create(client=office, name="East office")
    group = RequestCategory.objects.create(key="office", name="Office")
    category = RequestCategory.objects.create(key="mail", name="Correspondence", parent=group)
    team = Team.objects.create(slug="office", name="Office")
    zone = ZoneInfo("America/New_York")
    day = timezone.localdate(timezone=zone) + timedelta(days=getattr(request, "param", 1))
    start = datetime(day.year, day.month, day.day, 9, tzinfo=zone)
    end = start + timedelta(hours=1)
    schedule = Schedule.objects.create(
        site=site,
        actor=member,
        category=category,
        weekdays=[day.weekday()],
        first_on=day,
        starts_at=start.time(),
        ends_at=end.time(),
        time_zone=zone.key,
        reason="Private schedule note.",
    )
    actor = system_account()
    ticket = ServiceRequest.objects.create(
        created_by=actor,
        number="REQ-000700",
        subject="Office correspondence",
        channel="internal",
        category=category,
        client=office,
        site=site,
        team=team,
    )
    return Occurrence.objects.create(
        actor=actor,
        schedule=schedule,
        ticket=ticket,
        service_date=day,
        starts_at=start.astimezone(UTC),
        ends_at=end.astimezone(UTC),
    )


def decide(pickup, status="collected", **kwargs):
    return record_outcome(
        actor=kwargs.pop("actor", pickup.schedule.actor),
        ticket=pickup.ticket,
        expected_revision=kwargs.pop("expected_revision", pickup.ticket.revision),
        status=status,
        reason=kwargs.pop("reason", REASON),
        **kwargs,
    )


def test_closed_ticket_decisions_append_and_leave_status_unchanged(pickup):
    ticket = set_status(pickup.ticket, Status.CLOSED)
    actor = pickup.schedule.actor
    assert staff_pickup(actor=actor, ticket=ticket).summary.status == "pending"
    revision = ticket.revision
    first = decide(pickup, reason=f" {REASON} ")
    assert first.reason == REASON and first.actor == actor
    assert not is_missed(pickup, first, pickup.ends_at)
    entry = ticket.entries.get(event_action="pickup_changed")
    assert entry.author == actor
    assert timeline.describe([entry])[0].phrase == "Pickup changed from Pending to Collected"
    event = AuditEvent.objects.get(action="request.pickup_changed")
    assert event.actor == actor and event.object_id == str(ticket.pk)
    assert (
        entry.event_data
        == event.after
        == {
            "old": "pending",
            "new": "collected",
            "occurrence_id": pickup.pk,
            "outcome_id": first.pk,
        }
    )
    assert not event.reason
    with pytest.raises(ValidationError, match="ticket changed"):
        decide(pickup, "cancelled")
    ticket.refresh_from_db()
    decide(pickup, "pending", reason="The earlier update was for another office.")
    ticket.refresh_from_db()
    decide(pickup, "cancelled", reason="Office closed today.")
    ticket.refresh_from_db()
    assert ticket.status == Status.CLOSED and ticket.revision == revision + 3
    assert list(pickup.outcomes.order_by("revision").values_list("revision", "status")) == [
        (1, "collected"),
        (2, "pending"),
        (3, "cancelled"),
    ]


def test_invalid_outcomes_cannot_advance_ticket(pickup):
    for invalid in (None, " ", "bad\x00", "a" * 2001):
        with pytest.raises(ValidationError, match="reason"):
            decide(pickup, reason=invalid)
    for invalid in ("pending", "missed", "complete"):
        with pytest.raises(ValidationError, match="status"):
            decide(pickup, invalid)
    for invalid in (None, True, 0, 1.0):
        with pytest.raises(ValidationError, match="ticket changed"):
            decide(pickup, expected_revision=invalid)
    assert not pickup.outcomes.exists()
    assert not pickup.ticket.entries.exists()


def test_actor_and_ordinary_scope_rechecked(pickup, make_user):
    actor = pickup.schedule.actor
    portal = make_user("portal_office", client=pickup.ticket.client)
    for forbidden in (portal, pickup.actor):
        with pytest.raises(PermissionDenied):
            decide(pickup, actor=forbidden)
    TeamPolicy.objects.create(is_enabled=True)
    assert staff_pickup(actor=actor, ticket=pickup.ticket) is None
    with pytest.raises(ServiceRequest.DoesNotExist):
        decide(pickup)
    assert not pickup.outcomes.exists()


def test_audit_failure_rolls_back_decision_and_timeline(pickup, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        decide(pickup)
    assert not pickup.outcomes.exists() and not pickup.ticket.entries.exists()
    assert ServiceRequest.objects.get(pk=pickup.ticket_id).revision == pickup.ticket.revision


@pytest.mark.django_db(transaction=True)
def test_concurrent_choices_advance_once(pickup):
    barrier = Barrier(2)

    def attempt(status):
        try:
            barrier.wait(timeout=10)
            decide(pickup, status)
            return "saved"
        except ValidationError as exc:
            return exc.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = pool.map(attempt, ("collected", "cancelled"))
    assert sorted(results) == ["saved", "stale"]
    assert pickup.outcomes.count() == 1
    assert pickup.ticket.entries.filter(event_action="pickup_changed").count() == 1
    assert AuditEvent.objects.filter(action="request.pickup_changed").count() == 1
