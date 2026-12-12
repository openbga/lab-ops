"""Ticket time follows the promised duration across changes of laboratory."""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from desk import services as desk
from locations.models import PerformingLaboratory, Region
from service_levels import services
from service_levels.forms import CalendarForm, TargetForm
from service_levels.models import BusinessCalendar, Holiday, RequestClock, ServiceTarget

from .test_clocks import WEEKDAYS, clock_of

pytestmark = pytest.mark.django_db
HOUR = timedelta(hours=1)
MONDAY = datetime(2026, 11, 16, 13, tzinfo=UTC)  # 08:00 New York
TUESDAY = datetime(2026, 11, 17, 0, tzinfo=UTC)


def target(name, **scope):
    return ServiceTarget.objects.create(
        name=name, first_response_minutes=240, resolution_minutes=360, **scope
    )


def move(ticket, network, code="CENTRAL"):
    return desk.assign(
        actor=network.admin,
        request=ticket,
        expected_revision=ticket.revision,
        team=network.teams[code],
        reason="Local coverage",
    )


@pytest.fixture
def calendars(regional_network):
    offices = regional_network.laboratories
    source = BusinessCalendar.objects.create(name="Morning", hours=WEEKDAYS)
    destination = BusinessCalendar.objects.create(name="Day", timezone="UTC", hours=WEEKDAYS)
    target("Original", laboratory=offices["MAIN"], calendar=source, pause_on_third_party=True)
    ServiceTarget.objects.create(
        name="Short", laboratory=offices["CENTRAL"], calendar=destination, resolution_minutes=30
    )
    return source, destination


def test_location_before_category_and_priority(regional_network, category, new_request):
    labs = regional_network.laboratories
    regions = regional_network.regions
    general = target("Exact", category=category, priority="urgent")
    regional = target("By region", region=regions["NORTH"])
    local = target("By laboratory", laboratory=labs["MAIN"])
    both = target("Both", laboratory=labs["MAIN"], region=regions["NORTH"])
    specific = target(
        "Both and group", laboratory=labs["MAIN"], region=regions["NORTH"], category=category.parent
    )
    target("Different laboratory", laboratory=labs["SOUTH"], category=category)
    target("Different region", region=regions["CENTRAL"], category=category)
    assert clock_of(new_request(priority="urgent")).target == local
    for expected in (specific, both, local, regional, general):
        ticket = new_request(country="CA", priority="urgent")
        assert clock_of(ticket).target == expected
        ServiceTarget.objects.filter(pk=expected.pk).update(is_active=False)
    assert not RequestClock.objects.filter(request=new_request(country="CA")).exists()


def test_calendar_counts_its_own_holiday_and_repeated_hour(admin, frozen, new_request):
    zone = "Europe/Berlin"
    calendar = services.create_calendar(
        actor=admin, name="Early", timezone=zone, hours={"sun": [["00:00", "04:00"]]}
    )
    target("Early Sunday", calendar=calendar)
    with timezone.override(ZoneInfo("Pacific/Auckland")):
        # Midnight Sunday in Berlin. The repeated hour counts twice.
        start = frozen(datetime(2026, 10, 24, 22, tzinfo=UTC))
        first = clock_of(new_request())
        assert first.calendar_timezone == zone
        assert first.first_response_due_at == start + 4 * HOUR
        assert first.first_response_due_at.astimezone(ZoneInfo(zone)).hour == 3
        Holiday.objects.create(calendar=calendar, date=date(2026, 10, 25), name="Local holiday")
        assert clock_of(new_request()).first_response_due_at == datetime(2026, 11, 1, 3, tzinfo=UTC)
    with pytest.raises(ValidationError, match="valid time zone"):
        services.create_calendar(
            actor=admin, name="Unknown", timezone="Invalid/Zone", hours=WEEKDAYS
        )


@pytest.mark.parametrize("status", ["waiting_client", "waiting_third_party", "resolved"])
def test_transfer_during_pause_or_resolution(
    regional_network, calendars, new_request, set_status, frozen, status
):
    source, destination = calendars
    ticket = new_request()
    frozen(MONDAY + HOUR)
    ticket = set_status(ticket, status)
    old = clock_of(ticket)
    # A later edit to the source zone cannot reinterpret elapsed work.
    BusinessCalendar.objects.filter(pk=source.pk).update(timezone="Asia/Tokyo")
    frozen(MONDAY + 3 * HOUR)
    moved = move(ticket, regional_network)
    saved = clock_of(moved)
    assert saved.calendar == destination and saved.calendar_timezone == "UTC"
    assert saved.calendar_started_at == frozen.now
    assert saved.elapsed_before_transfer == 3 * HOUR and saved.paused_seconds == 2 * 3600
    assert saved.resolution_minutes == 360 and saved.pause_on_third_party
    assert saved.paused_since == old.paused_since
    assert saved.resolution_met_at == old.resolution_met_at
    assert saved.first_response_met_at == old.first_response_met_at
    if status == "resolved":
        assert saved.first_response_due_at == old.first_response_due_at
        assert saved.resolution_due_at == old.resolution_due_at
    else:
        assert saved.first_response_due_at == MONDAY + 4 * HOUR
        assert saved.resolution_due_at == TUESDAY + 12 * HOUR
    # Another edit after transfer cannot change the zone of an open pause.
    BusinessCalendar.objects.filter(pk=destination.pk).update(name="Renamed", timezone="Asia/Tokyo")
    frozen(TUESDAY + 10 * HOUR)
    reopened = clock_of(set_status(moved, "open"))
    assert reopened.paused_seconds == 5 * 3600  # two hours at source, three at destination
    assert reopened.resolution_due_at == TUESDAY + 15 * HOUR
    assert not reopened.resolution_missed
    event = AuditEvent.objects.get(action="request.laboratory_transferred")
    assert event.reason == "Local coverage" and event.actor == regional_network.admin
    assert event.before["clock"]["calendar_name"] == "Morning"
    assert event.before["clock"]["timezone"] == "America/New_York"
    assert event.after["clock"]["calendar_name"] == "Day"
    assert event.after["clock"]["timezone"] == "UTC"
    assert event.after["clock"]["paused_seconds"] == 7200
    assert event.after["clock"]["transferred_at"] == (MONDAY + 3 * HOUR).isoformat()
    assert event.after["clock"]["resolution_due_at"] == saved.resolution_due_at.isoformat()
    if status != "resolved":
        assert event.after["clock"]["paused_since"] == (MONDAY + HOUR).isoformat()


def test_multiple_moves_freeze_previous_business_time_for_recalculation(
    regional_network, calendars, frozen, new_request, change_property
):
    target("Continuous", laboratory=regional_network.laboratories["SOUTH"])
    ticket = new_request()
    frozen(MONDAY + 3 * HOUR)
    moved = move(ticket, regional_network)
    assert clock_of(moved).resolution_due_at == TUESDAY + 10 * HOUR
    frozen(TUESDAY + 9 * HOUR)
    moved = move(moved, regional_network, "SOUTH")
    # Three hours in the first lab, then one before close and one after opening.
    clock = clock_of(moved)
    assert clock.elapsed_before_transfer == 5 * HOUR and clock.calendar_id is None
    assert clock.first_response_missed and clock.first_response_due_at == MONDAY + 4 * HOUR
    assert clock.resolution_due_at == TUESDAY + 10 * HOUR
    ServiceTarget.objects.create(
        name="Extended", laboratory=moved.laboratory, priority="low", resolution_minutes=8 * 60
    )
    assert clock_of(change_property(moved, priority="low")).resolution_due_at == TUESDAY + 12 * HOUR
    assert AuditEvent.objects.filter(action="request.laboratory_transferred").count() == 2


def test_fractional_transfer_at_a_closing_boundary(
    regional_network, calendars, new_request, frozen, set_status
):
    ticket = new_request()
    frozen(MONDAY + HOUR)
    ticket = set_status(ticket, "waiting_client")
    frozen(MONDAY + 3 * HOUR + timedelta(microseconds=250000))
    moved = move(ticket, regional_network)
    # Dropping a fraction of a second of work would push the exact 17:00 deadline
    # to Tuesday morning. The two parts of the open pause must also add up.
    assert clock_of(moved).first_response_due_at == MONDAY + 4 * HOUR
    frozen(MONDAY + 3 * HOUR + timedelta(minutes=30))
    resumed = clock_of(set_status(moved, "open"))
    assert resumed.paused_seconds == 9000
    assert resumed.resolution_due_at == TUESDAY + 12 * HOUR + timedelta(minutes=30)


def test_transfer_does_not_erase_an_existing_breach(
    regional_network, calendars, frozen, new_request
):
    ticket = new_request()
    clock = clock_of(ticket)
    breach = uuid4()
    frozen(MONDAY + 7 * HOUR)
    RequestClock.objects.filter(pk=clock.pk).update(
        resolution_breach_run=breach, resolution_breach_noticed_at=frozen.now
    )
    moved = clock_of(move(ticket, regional_network))
    assert moved.resolution_due_at == clock.resolution_due_at and moved.resolution_missed
    assert (
        moved.resolution_breach_run == breach and moved.resolution_breach_noticed_at == frozen.now
    )


def test_destination_without_target_keeps_original_clock(
    regional_network, calendars, frozen, new_request
):
    ticket = new_request()
    old = clock_of(ticket)
    frozen(MONDAY + HOUR)
    moved = clock_of(move(ticket, regional_network, "SOUTH"))
    assert moved.calendar == old.calendar and moved.target == old.target
    assert moved.first_response_due_at == old.first_response_due_at
    assert moved.resolution_due_at == old.resolution_due_at


def test_first_target_on_transfer_starts_now_and_respects_an_earlier_answer(
    regional_network, frozen, new_request, agent
):
    target("First", laboratory=regional_network.laboratories["CENTRAL"])
    ticket = new_request()
    answered = frozen(MONDAY + HOUR)
    desk.add_entry(
        actor=agent,
        request=ticket,
        kind="reply",
        body="Answered.",
        expected_revision=ticket.revision,
    )
    ticket.refresh_from_db()
    frozen(MONDAY + 7 * HOUR)
    saved = clock_of(move(ticket, regional_network))
    assert saved.first_response_met_at == answered and not saved.first_response_missed
    assert saved.resolution_due_at == frozen.now + 6 * HOUR
    assert "clock" not in AuditEvent.objects.get(action="request.laboratory_transferred").before


def test_stale_transfer_and_failed_audit_leave_clocks_unchanged(
    regional_network, calendars, frozen, new_request, monkeypatch
):
    ticket = new_request()
    frozen(MONDAY + HOUR)
    moved = move(ticket, regional_network)
    with pytest.raises(ValidationError, match="changed"):
        move(ticket, regional_network, "SOUTH")

    def fail(**kwargs):
        raise RuntimeError("No audit")

    monkeypatch.setattr(desk, "record_event", fail)
    with pytest.raises(RuntimeError, match="No audit"):
        move(moved, regional_network, "MAIN")
    assert clock_of(ticket).calendar == calendars[1]
    assert AuditEvent.objects.filter(action="request.laboratory_transferred").count() == 1


def test_single_laboratory_keeps_default_targets(client, admin, team):
    client.force_login(admin)
    assert {"laboratory", "region"}.isdisjoint(TargetForm().fields)
    assert "timezone" not in CalendarForm().fields
    calendar = BusinessCalendar.objects.create(name="Main", timezone="UTC", hours=WEEKDAYS)
    response = client.post(
        reverse("service_levels:calendar-edit", args=[calendar.pk]),
        {
            "name": "Main",
            "hours_mon": "9-15",
            "expected_revision": 1,
            "is_active": "on",
            "reason": "Change hours",
            "timezone": "Asia/Tokyo",
        },
    )
    assert response.status_code == 302
    calendar.refresh_from_db()
    assert calendar.timezone == "UTC"  # a hidden field cannot clear or replace a saved zone
    target("General")
    page = client.get(reverse("service_levels:target-list"))
    assert b'data-vr-col="laboratory"' not in page.content
    assert b'data-vr-col="region"' not in page.content
    calendar_page = client.get(reverse("service_levels:calendar-list"))
    assert b'data-vr-col="timezone"' not in calendar_page.content
    with pytest.raises(ValidationError, match="laboratory"):
        services.create_target(
            actor=admin, name="Local", laboratory=team.laboratory, resolution_minutes=5
        )


def test_setup_rechecks_scope_and_rejects_duplicates(client, regional_network, agent):
    actor = regional_network.admin
    lab, region = regional_network.laboratories["NORTH"], regional_network.regions["SOUTH"]
    scope = {"laboratory": lab, "region": region}
    target("Base")
    target("One laboratory", laboratory=lab)
    specific = services.create_target(actor=actor, name="Specific", resolution_minutes=5, **scope)
    with pytest.raises(ValidationError, match="already covers"):
        services.create_target(actor=actor, name="Duplicate", resolution_minutes=3, **scope)
    with pytest.raises(IntegrityError), transaction.atomic():
        target("Duplicate", **scope)
    with pytest.raises(PermissionDenied):
        services.create_target(actor=agent, name="Invalid", resolution_minutes=1, region=region)
    client.force_login(actor)
    for query in ("North laboratory", "South"):
        page = client.get(reverse("service_levels:target-list"), {"q": query, "sort": "region"})
        assert specific in page.context["page_obj"]
    url = reverse("service_levels:target-edit", args=[specific.pk])
    values = {
        "name": "Specific",
        "region": region.pk,
        "resolution_time": "1",
        "resolution_unit": "hours",
        "first_response_unit": "minutes",
        "is_active": "on",
        "reason": "Broader coverage",
        "expected_revision": 1,
    }
    assert client.post(url, values).status_code == 302
    assert "changed after" in str(
        client.post(url, {**values, "resolution_time": "2"}).context["form"].errors
    )
    event = AuditEvent.objects.get(action="target.updated")
    assert event.before["laboratory"] == lab.pk and event.after["laboratory"] is None
    assert event.after["region"] == region.pk
    PerformingLaboratory.objects.filter(pk=lab.pk).update(is_active=False)
    Region.objects.filter(pk=region.pk).update(is_active=False)
    for name, value in scope.items():
        with pytest.raises(ValidationError, match="active"):
            services.create_target(
                actor=actor, name="Stale", priority="high", resolution_minutes=10, **{name: value}
            )
        assert value not in TargetForm().fields[name].queryset


def test_calendar_zone_form_search_history_and_stale_change(client, regional_network):
    client.force_login(regional_network.admin)
    create = reverse("service_levels:calendar-create")
    data = {"name": "Dispatch", "hours_thu": "7-19"}
    bad = client.post(create, {**data, "timezone": "Example/NotAZone"})
    assert "timezone" in bad.context["form"].errors
    assert bad.context["form"]["hours_thu"].value() == "7-19"
    assert client.post(create, data).status_code == 302
    calendar = BusinessCalendar.objects.get()
    assert calendar.effective_timezone == "America/New_York"
    edit = reverse("service_levels:calendar-edit", args=[calendar.pk])
    data.update(timezone="Australia/Sydney", expected_revision=1, is_active="on", reason="Local")
    assert client.post(edit, data).status_code == 302
    stale = client.post(edit, {**data, "timezone": "UTC"})
    assert "changed after" in str(stale.context["form"].errors)
    event = AuditEvent.objects.get(action="calendar.updated")
    assert event.before["timezone"] == "" and event.after["timezone"] == "Australia/Sydney"
    for query, count in (("sydney", 1), ("York", 0)):
        page = client.get(reverse("service_levels:calendar-list"), {"q": query, "sort": "timezone"})
        assert len(page.context["page_obj"]) == count


@pytest.mark.django_db(transaction=True)
def test_overlap_with_previous_writer_and_refusal_to_drop_regional_data(
    regional_network, frozen, new_request
):
    previous = [("service_levels", "0003_breach_notices")]
    apps = MigrationExecutor(connection).loader.project_state(previous).apps
    old_calendar = apps.get_model("service_levels", "BusinessCalendar")
    old_clock = apps.get_model("service_levels", "RequestClock")
    ticket = new_request()
    calendar = old_calendar.objects.create(name="Legacy", hours=WEEKDAYS)
    old_clock.objects.create(request_id=ticket.pk, calendar_id=calendar.pk, resolution_minutes=120)
    stored = BusinessCalendar.objects.get(pk=calendar.pk)
    assert stored.timezone == ""
    BusinessCalendar.objects.filter(pk=calendar.pk).update(timezone="Europe/Berlin")
    clock = clock_of(ticket)
    assert (
        clock.elapsed_before_transfer == timedelta()
        and clock.effective_timezone == "America/New_York"
    )
    # Keep later migrations installed when 0004 refuses reversal.
    with pytest.raises(IrreversibleError, match="calendar"), transaction.atomic():
        MigrationExecutor(connection).migrate(previous)
    BusinessCalendar.objects.filter(pk=calendar.pk).update(timezone="")
    chosen = target("Regional", region=regional_network.regions["NORTH"])
    with pytest.raises(IrreversibleError, match="target"), transaction.atomic():
        MigrationExecutor(connection).migrate(previous)
    ServiceTarget.objects.filter(pk=chosen.pk).update(region=None)
    RequestClock.objects.filter(pk=clock.pk).update(calendar_started_at=frozen.now)
    with pytest.raises(IrreversibleError, match="transfer"), transaction.atomic():
        MigrationExecutor(connection).migrate(previous)
    assert clock_of(ticket).calendar_started_at == frozen.now
