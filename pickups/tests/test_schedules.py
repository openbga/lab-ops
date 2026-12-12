"""Standing appointments for synthetic office correspondence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from importlib import import_module
from threading import Barrier
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.http import Http404
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite
from core.models import AuditEvent
from desk.models import Channel, EntryKind
from desk.services import create_request
from desk.tests.conftest import make_user as make_user
from jobs.models import JobSettings
from locations.models import Region, RegionCountry
from pickups import services
from pickups.calendar import window
from pickups.models import Escalation, Occurrence, Outcome, PickupStatus, Schedule, Stop
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    client = Client.objects.create(name="Example Offices", country="US")
    return ClientSite.objects.create(client=client, name="Front office")


@pytest.fixture
def category():
    group = RequestCategory.objects.create(key="admin", name="Administration")
    return RequestCategory.objects.create(key="office", name="Office correspondence", parent=group)


@pytest.fixture
def manager(make_user):
    return make_user("office", "account_manager")


@pytest.fixture
def details(manager, site, category):
    tomorrow = timezone.now().date() + timedelta(days=1)
    return dict(
        actor=manager,
        site_id=site.pk,
        client_id=site.client_id,
        category_id=category.pk,
        weekdays=[4, 0],
        first_on=tomorrow,
        last_on=None,
        starts_at=time(9),
        ends_at=time(10),
        time_zone="UTC",
        reason="  Agreed with the office  ",
    )


def stop(schedule, **changes):
    values = dict(
        actor=schedule.actor,
        client_id=schedule.site.client_id,
        site_id=schedule.site_id,
        schedule_id=schedule.pk,
        reason="  Office relocation  ",
    )
    return services.stop_schedule(**(values | changes))


def test_stop_preserves_schedule_and_audits_without_free_text(details, manager, make_user):
    schedule = services.create_schedule(**details)
    other = make_user("services", "client_services")
    decision = stop(schedule, actor=other)
    assert schedule.reason == "Agreed with the office" and schedule.weekdays == [0, 4]
    assert decision.reason == "Office relocation" and decision.actor == other
    events = AuditEvent.objects.filter(object_type="pickups.schedule", object_id=str(schedule.pk))
    assert set(events.values_list("action", "actor_id")) == {
        ("pickups.created", manager.pk),
        ("pickups.stopped", other.pk),
    }
    for event in events:
        assert not event.reason and not event.before
        assert event.after in ({}, {"stop": decision.pk})
    with pytest.raises(ValidationError, match="already stopped"):
        stop(schedule)
    assert services.create_schedule(**details) != schedule


def test_current_human_directory_managers_only(details, manager, site, make_user):
    schedule = services.create_schedule(**details)
    automated = make_user("automatic", "admin")
    JobSettings.objects.update_or_create(pk=1, defaults={"system_account": automated})
    reader = make_user("reader", "supervisor")
    assert services.sites_for(reader).get() == site
    assert not services.sites_for(automated).exists()
    stale = services.sites_for(manager)
    User.objects.filter(pk=manager.pk).update(is_active=False)
    assert not stale.exists()
    portal = make_user("portal", client=site.client)
    with pytest.raises(PermissionDenied):
        services.sites_for(portal)
    for actor in (manager, reader, portal, automated, None):
        with pytest.raises(PermissionDenied):
            services.create_schedule(**(details | {"actor": actor}))
        with pytest.raises(PermissionDenied):
            stop(schedule, actor=actor)
    assert not Stop.objects.exists()
    stop(schedule, actor=make_user("administrator", "admin"))


def test_directory_and_effective_site_country_both_required(details, manager, site):
    schedule = services.create_schedule(**details)
    region = Region.objects.create(name="Home")
    RegionCountry.objects.create(region=region, country="US")
    RegionGrant.objects.create(user=manager, granted_by=manager, region=region)
    RegionPolicy.objects.create(is_enabled=True)
    assert services.sites_for(manager).get() == site  # fallback to client's country
    ClientSite.objects.filter(pk=site.pk).update(country="CA")
    assert not services.sites_for(manager).exists()
    with pytest.raises(Http404):
        stop(schedule)
    with pytest.raises(Http404):
        services.create_schedule(**details)
    Client.objects.filter(pk=site.client_id).update(country="CA")
    ClientSite.objects.filter(pk=site.pk).update(country="US", is_active=False)
    # The only matching address is inactive, so the directory itself is out of scope.
    assert not services.sites_for(manager).exists()
    ClientSite.objects.filter(pk=site.pk).update(is_active=True)
    assert services.sites_for(manager).get() == site
    ClientSite.objects.filter(pk=site.pk).update(country="")
    RegionGrant.objects.create(user=manager, granted_by=manager, region=None)
    stop(schedule)


def test_ids_must_be_nested(details, site):
    schedule = services.create_schedule(**details)
    other = Client.objects.create(name="Another office")
    sibling = ClientSite.objects.create(client=site.client, name="Back office")
    with pytest.raises(Http404):
        services.create_schedule(**(details | {"client_id": other.pk}))
    for invalid in ({"client_id": other.pk}, {"site_id": sibling.pk}, {"schedule_id": 0}):
        with pytest.raises(Http404):
            stop(schedule, **invalid)
    assert not Stop.objects.exists()


@pytest.mark.parametrize("model", [Client, ClientSite])
def test_inactive_can_stop_only(details, model):
    schedule = services.create_schedule(**details)
    model.objects.update(is_active=False)
    stop(schedule)
    with pytest.raises(ValidationError, match="active"):
        services.create_schedule(**details)


@pytest.mark.parametrize(
    "field,value",
    [("is_active", False), ("is_restricted", True), ("is_complaint", True), ("preset", "privacy")],
)
def test_checks_current_category_and_group(details, category, field, value):
    assert services.eligible_categories().get() == category
    with pytest.raises(ValidationError, match="category"):
        services.create_schedule(**(details | {"category_id": category.parent_id}))
    for record in (category, category.parent):
        rows = RequestCategory.objects.filter(pk=record.pk)
        rows.update(**{field: value})
        assert not services.eligible_categories().exists()
        with pytest.raises(ValidationError, match="category"):
            services.create_schedule(**details)
        rows.update(**{field: getattr(record, field)})


@pytest.mark.parametrize(
    "invalid",
    [
        {"weekdays": []},
        {"weekdays": [0, 0]},
        {"weekdays": [7]},
        {"weekdays": [True]},
        {"weekdays": ["1"]},
        {"time_zone": "invalid/zone"},
        {"time_zone": ""},
        {"starts_at": time(11)},
        {"ends_at": time(9)},
        {"starts_at": time(8, 2, 1)},
        {"ends_at": time(10, tzinfo=UTC)},
        {"first_on": date.min},
        {"last_on": date.min},
        {"reason": " "},
        {"reason": "x" * 2001},
        {"reason": "x\0"},
    ],
)
def test_validation_at_write_boundary(details, invalid):
    with pytest.raises(ValidationError):
        services.create_schedule(**(details | invalid))
    assert not Schedule.objects.exists()
    if "reason" in invalid:
        schedule = services.create_schedule(**details)
        with pytest.raises(ValidationError):
            stop(schedule, **invalid)


def test_first_matching_window_uses_site_date_and_rejects_exact_end(details, monkeypatch):
    # In Los Angeles the previous day is still in progress.
    now = datetime(2030, 1, 2, 2, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: now)
    local = date(2030, 1, 1)
    values = details | dict(
        first_on=local,
        last_on=local,
        weekdays=[local.weekday()],
        starts_at=time(17),
        ends_at=time(18),
        time_zone="America/Los_Angeles",
    )
    with pytest.raises(ValidationError, match="ended"):
        services.create_schedule(**values)
    services.create_schedule(**(values | {"ends_at": time(18, 1)}))
    tomorrow = local + timedelta(days=1)
    values["weekdays"] = [tomorrow.weekday()]
    with pytest.raises(ValidationError, match="weekday"):
        services.create_schedule(**values)
    services.create_schedule(**(values | {"last_on": tomorrow}))


def test_duplicates_require_an_actual_common_service_date(details):
    first = details["first_on"]
    values = details | {"weekdays": [first.weekday()], "last_on": first + timedelta(days=8)}
    services.create_schedule(**values)
    with pytest.raises(ValidationError, match="already"):
        services.create_schedule(
            **(
                details
                | dict(
                    weekdays=[first.weekday(), (first.weekday() + 1) % 7],
                    first_on=first + timedelta(days=7),
                )
            )
        )
    services.create_schedule(**(values | {"starts_at": time(8)}))
    services.create_schedule(
        **(details | dict(first_on=first + timedelta(days=8), weekdays=[first.weekday()]))
    )


def test_both_writes_roll_back_if_audit_fails(details):
    with (
        patch.object(services, "record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        services.create_schedule(**details)
    assert not Schedule.objects.exists()
    schedule = services.create_schedule(**details)
    with (
        patch.object(services, "record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        stop(schedule)
    assert not Stop.objects.exists()


def test_postgres_preserves_every_row_and_refuses_reversal(details, manager, category, site):
    schedule = services.create_schedule(**(details | {"weekdays": list(range(7))}))
    ticket = create_request(
        actor=manager,
        category=category,
        client=site.client,
        site=site,
        channel=Channel.INTERNAL,
        subject="Office correspondence",
        first_entry_kind=EntryKind.NOTE,
        first_entry_body="Appointment booked.",
    )
    day = schedule.first_on
    start, end = window(schedule, day)
    visit = Occurrence.objects.create(
        schedule=schedule,
        actor=manager,
        ticket=ticket,
        service_date=day,
        starts_at=start,
        ends_at=end,
    )
    missed = Escalation.objects.create(occurrence=visit, actor=manager, recipient_count=0)
    outcome = Outcome.objects.create(
        occurrence=visit,
        actor=manager,
        revision=1,
        status=PickupStatus.COLLECTED,
        reason="Office confirmed",
    )
    for row in (schedule, visit, missed, outcome, stop(schedule)):
        records = type(row).objects.filter(pk=row.pk)
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            records.update(actor=manager)
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"DELETE FROM {row._meta.db_table} WHERE id = %s", [row.pk])
    for revision in (0, 1):
        with pytest.raises(IntegrityError), transaction.atomic():
            Outcome.objects.create(
                occurrence=visit,
                actor=manager,
                revision=revision,
                status=PickupStatus.PENDING,
                reason="Checking",
            )
    reverse = import_module("pickups.migrations.0001_initial").REVERSE
    with pytest.raises(DatabaseError, match="Cannot reverse pickups"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(reverse)


@pytest.mark.django_db(transaction=True)
def test_simultaneous_create_and_stop_each_append_once(details):
    barrier = Barrier(2)

    def save(schedule):
        try:
            barrier.wait(timeout=10)
            return stop(schedule) if schedule else services.create_schedule(**details)
        except ValidationError as error:
            assert "already" in str(error)
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as workers:
        target = None
        for model in (Schedule, Stop):
            pending = [workers.submit(save, target) for _ in range(2)]
            results = [task.result(timeout=30) for task in pending]
            target = model.objects.get()
            assert None in results and target in results
    assert AuditEvent.objects.filter(object_type="pickups.schedule").count() == 2


def test_requires_a_leaf_and_an_existing_category(details, category):
    RequestCategory.objects.create(key="other", name="Other", parent=category)
    assert not services.eligible_categories().exists()
    for category_id in [category.pk, 0, None]:
        with pytest.raises(ValidationError, match="category"):
            services.create_schedule(**(details | {"category_id": category_id}))


@pytest.mark.django_db(transaction=True)
def test_rechecks_country_after_directory_lock_wait(details, site, manager, monkeypatch):
    region = Region.objects.create(name="Home")
    RegionCountry.objects.create(region=region, country="US")
    RegionGrant.objects.create(user=manager, granted_by=manager, region=region)
    RegionPolicy.objects.create(is_enabled=True)
    barrier = Barrier(2)
    lock = services.locked_client

    def wait_for_edit(*args):
        barrier.wait(timeout=10)
        return lock(*args)

    def save():
        try:
            with pytest.raises(Http404):
                services.create_schedule(**details)
        finally:
            connection.close()

    monkeypatch.setattr(services, "locked_client", wait_for_edit)
    with ThreadPoolExecutor(1) as worker:
        with transaction.atomic():
            Client.objects.select_for_update().get(pk=site.client_id)
            ClientSite.objects.filter(pk=site.pk).update(country="CA")
            pending = worker.submit(save)
            barrier.wait(timeout=10)
        pending.result(timeout=30)
    assert not Schedule.objects.exists()
