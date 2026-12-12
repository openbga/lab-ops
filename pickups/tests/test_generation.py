"""The scheduled job shares ordinary ticket intake and commits one service date at a time."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import OperationalError, transaction
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite
from core.models import AuditEvent
from desk import pickups as intake
from desk.models import Channel, EntryKind, ServiceRequest
from jobs.actor import system_account, system_account_id
from nonconformance.tests.test_review_trends_round3_writers import background
from pickups import jobs
from pickups.models import Occurrence, Schedule
from pickups.services import stop_schedule
from request_forms.models import RequestTemplate
from routing import engine, placement
from service_levels.models import RequestClock, ServiceTarget
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db

MIDNIGHT = datetime(2027, 1, 4, 5, tzinfo=UTC)  # Monday in Toronto
FIRST = MIDNIGHT.date()
DAY = timedelta(days=1)


@pytest.fixture
def schedule():
    manager = User.objects.create_user("office_manager", "office@example.invalid")
    manager.groups.add(Group.objects.get_or_create(name="admin")[0])
    client = Client.objects.create(name="Example office", country="DE")
    site = ClientSite.objects.create(name="West wing", client=client, country="CA")
    category = RequestCategory.objects.create(
        key="letters",
        name="Office correspondence",
        parent=RequestCategory.objects.create(key="office", name="Office"),
        default_priority=Priority.HIGH,
    )
    return Schedule.objects.create(
        site=site,
        category=category,
        weekdays=[0, 2, 4],
        first_on=FIRST,
        starts_at=time(8, 15),
        ends_at=time(9, 30),
        time_zone="America/Toronto",
        actor=manager,
        reason="Private schedule reason",
    )


def stop(schedule):
    stop_schedule(
        actor=schedule.actor,
        client_id=schedule.site.client_id,
        site_id=schedule.site_id,
        schedule_id=schedule.pk,
        reason="Office closed.",
    )


def test_local_midnight_opens_once_with_current_placement_and_clocks(schedule, regional_network):
    network = regional_network
    rule = placement.save(
        actor=network.admin,
        reason="Local handling of correspondence.",
        definition=placement.Definition(
            name="Canadian office", country="CA", team=str(network.teams["NORTH"].pk)
        ),
    )
    target = ServiceTarget.objects.create(
        name="Office requests",
        laboratory=network.laboratories["NORTH"],
        resolution_minutes=360,
        first_response_minutes=45,
    )
    RequestTemplate.objects.create(
        key="letters", name="One-time pickup", category=schedule.category
    )
    with timezone.override("Asia/Tokyo"):
        assert jobs.run_pickups(MIDNIGHT - timedelta(seconds=1))["generated"] == 0
        assert system_account_id() is None
        assert jobs.run_pickups(MIDNIGHT)["generated"] == 1
        assert jobs.run_pickups(MIDNIGHT)["generated"] == 0

    pickup = schedule.occurrences.get()
    assert pickup.service_date == FIRST
    assert pickup.starts_at == MIDNIGHT + timedelta(hours=8, minutes=15)
    assert pickup.ends_at == MIDNIGHT + timedelta(hours=9, minutes=30)
    ticket = pickup.ticket
    actor = system_account()
    assert pickup.actor == ticket.created_by == actor
    assert ticket.entries.exclude(author=actor).count() == 0
    assert ticket.entries.get(kind=EntryKind.NOTE).body == "Opened from a standing pickup schedule."
    assert ticket.subject == "Standing pickup · 2027-01-04"
    assert ticket.channel == Channel.INTERNAL and ticket.priority == Priority.HIGH
    assert not hasattr(ticket, "filled_form")
    assert ticket.site == schedule.site and ticket.client == schedule.site.client
    assert ticket.category == schedule.category
    assert ticket.country == "CA" and ticket.region == network.regions["NORTH"]
    assert ticket.team == network.teams["NORTH"] and ticket.rule_runs.get().rule == rule
    assert ticket.laboratory == network.laboratories["NORTH"] and ticket.clock.target == target
    event = AuditEvent.objects.get(action="request.pickup_created")
    assert event.actor == actor and event.object_id == str(ticket.pk)
    assert not event.reason and schedule.reason not in str(event.after)
    assert event.after["occurrence_id"] == pickup.pk and event.after["schedule_id"] == schedule.pk


def test_one_schedule_defers_after_seven_dates_and_resumes_in_order(schedule):
    now = MIDNIGHT + 16 * DAY
    assert jobs.run_pickups(now)["generated"] == 7
    assert jobs.run_pickups(now)["generated"] == 1
    assert list(
        schedule.occurrences.order_by("service_date").values_list("service_date", flat=True)
    ) == [FIRST + i * DAY for i in (0, 2, 4, 7, 9, 11, 14, 16)]


def test_stale_candidate_cannot_duplicate_a_ticket_or_skip_a_date(schedule):
    assert jobs.run_pickups(MIDNIGHT)["generated"] == 1
    assert not jobs._generate(schedule.pk, FIRST)
    assert not jobs._generate(schedule.pk, FIRST + 4 * DAY)
    stop(schedule)
    assert not jobs._generate(schedule.pk, FIRST + 2 * DAY)
    assert ServiceRequest.objects.count() == 1


def test_catch_up_rotates_and_stops_at_final_service_date(schedule, monkeypatch):
    monkeypatch.setattr(jobs, "BATCH_SIZE", 2)
    other = Schedule.objects.create(
        actor=schedule.actor,
        site=schedule.site,
        category=schedule.category,
        first_on=FIRST,
        last_on=FIRST + 2 * DAY,
        weekdays=[0, 1, 2, 3, 4],
        starts_at=time(11),
        ends_at=time(12),
        time_zone="America/Toronto",
        reason="Additional correspondence.",
    )
    now = MIDNIGHT + 7 * DAY
    assert jobs.run_pickups(now)["generated"] == 2
    assert schedule.occurrences.count() == 2
    assert jobs.run_pickups(now)["generated"] == 2
    assert other.occurrences.count() == 2
    assert jobs.run_pickups(now)["generated"] == 2
    assert schedule.occurrences.count() == 4
    assert jobs.run_pickups(now)["generated"] == 1
    assert jobs.run_pickups(now)["generated"] == 0
    assert list(
        other.occurrences.order_by("service_date").values_list("service_date", flat=True)
    ) == [FIRST, FIRST + DAY, FIRST + 2 * DAY]
    assert Occurrence.objects.filter(escalation__isnull=False).count() == 6
    assert ServiceRequest.objects.count() == 7


@pytest.mark.parametrize(
    ("source", "field", "value"),
    [
        ("client", "is_active", False),
        ("site", "is_active", False),
        ("group", "is_active", False),
        ("group", "is_restricted", True),
        ("category", "is_active", False),
        ("category", "is_complaint", True),
        ("category", "preset", "privacy"),
        ("category", "is_restricted", True),
        ("team", "is_active", False),
    ],
)
def test_unavailable_schedule_catches_up_only_when_eligible(schedule, source, field, value):
    team = Team.objects.create(name="Office team", slug="office")
    RequestCategory.objects.filter(pk=schedule.category_id).update(default_team=team)
    record = {
        "client": schedule.site.client,
        "site": schedule.site,
        "category": schedule.category,
        "group": schedule.category.parent,
        "team": team,
    }[source]
    row = type(record).objects.filter(pk=record.pk)
    row.update(**{field: value})
    assert jobs.run_pickups(MIDNIGHT)["unavailable"] == 1
    assert not ServiceRequest.objects.exists() and not Occurrence.objects.exists()
    row.update(**{field: getattr(record, field)})
    ClientSite.objects.filter(pk=schedule.site_id).update(country="")
    assert jobs.run_pickups(MIDNIGHT + DAY)["generated"] == 1
    occurrence = schedule.occurrences.get()
    assert occurrence.service_date == FIRST
    assert occurrence.ticket.team == team and occurrence.ticket.country == "DE"


def test_automated_intake_refuses_a_human_even_an_administrator(schedule):
    system_account()
    with pytest.raises(PermissionDenied):
        intake._open(actor=schedule.actor, schedule=schedule, service_date=FIRST)
    assert not ServiceRequest.objects.exists()


def test_failed_audit_rolls_back_ticket_clock_and_date(schedule, monkeypatch):
    ServiceTarget.objects.create(name="Office", first_response_minutes=30, resolution_minutes=120)

    def fail(**kwargs):
        assert ServiceRequest.objects.exists() and Occurrence.objects.exists()
        assert RequestClock.objects.exists()
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            jobs.run_pickups(MIDNIGHT)
    assert not ServiceRequest.objects.exists() and not Occurrence.objects.exists()
    assert not AuditEvent.objects.filter(action="request.created").exists()
    assert not RequestClock.objects.exists()
    assert jobs.run_pickups(MIDNIGHT)["generated"] == 1


def test_first_use_and_routing_contention_preserve_the_next_day(schedule, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "system_account", lambda *, nowait: None)
        assert jobs.run_pickups(MIDNIGHT)["busy"] == 1

    def busy(*args, **kwargs):
        raise engine.Busy("Try again.")

    with monkeypatch.context() as patch:
        patch.setattr("routing.actions.route_new", busy)
        assert jobs.run_pickups(MIDNIGHT)["busy"] == 1
    assert not ServiceRequest.objects.exists() and not Occurrence.objects.exists()
    assert jobs.run_pickups(MIDNIGHT)["generated"] == 1


def test_other_database_errors_reach_the_runner(schedule, monkeypatch):
    def fail(*args, **kwargs):
        raise OperationalError("Unexpected error")

    monkeypatch.setattr(jobs, "system_account", fail)
    with pytest.raises(OperationalError):
        jobs.run_pickups(MIDNIGHT)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["stop", "generate", "deactivate"])
def test_concurrent_changes_defer_and_recheck(schedule, operation):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if operation == "stop":
                stop(schedule)
            elif operation == "generate":
                assert jobs.run_pickups(MIDNIGHT)["generated"] == 1
            else:
                ClientSite.objects.filter(pk=schedule.site_id).update(is_active=False)
            other, _ = background(pool, lambda: jobs.run_pickups(MIDNIGHT))
            result = other.result(timeout=10)
            assert result["busy"] == 1 and result["generated"] == 0
    assert jobs.run_pickups(MIDNIGHT)["generated"] == 0
    assert (
        schedule.occurrences.count()
        == ServiceRequest.objects.count()
        == int(operation == "generate")
    )


def test_stop_preserves_existing_ticket_and_escalates_miss(schedule):
    assert jobs.run_pickups(MIDNIGHT)["generated"] == 1
    stop(schedule)
    result = jobs.run_pickups(MIDNIGHT + 2 * DAY)
    assert result["generated"] == 0 and result["missed"] == 1
    assert schedule.occurrences.get().service_date == FIRST
