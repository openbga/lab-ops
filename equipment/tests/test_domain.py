"""An asset and its dates and events share one history and one write lock."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.utils import timezone

from clients.models import Client
from core import history
from core.models import AuditEvent, RecordRevision
from core.modules import ModuleOff
from equipment import selectors, services
from equipment.models import Asset, Event, Kind
from locations.models import PerformingLaboratory
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db

DAY = date(2025, 1, 3)
NEXT = date(2025, 4, 12)
LATER = date(2025, 5, 2)
REASON = "Updated the register from the office copy."


def _change(actor, asset):
    return {"actor": actor, "asset": asset, "expected_revision": asset.revision}


def _record(actor, asset, **changes):
    details = dict(kind=Kind.MAINTENANCE, occurred_on=DAY, note="Office report A", next_due_on=NEXT)
    return services.record(**_change(actor, asset), **(details | changes))


def _correct(actor, asset, event, **changes):
    details = dict(
        occurred_on=event.occurred_on, note=event.note, next_due_on=event.next_due_on, reason=REASON
    )
    return services.correct(**_change(actor, asset), event=event, **(details | changes))


def test_create_edit_and_retire_keep_one_attributed_history(asset, manager, custodian):
    assert asset.created_by == manager and asset.number == f"EQ-{asset.pk:06d}"
    event = _record(custodian, asset)
    corrected = _correct(manager, event.asset, event, note="Office report B", next_due_on=LATER)
    assert corrected.recorded_by == custodian and corrected.recorded_at == event.recorded_at
    edited = services.edit(
        **_change(manager, corrected.asset), reason=REASON, tag=" DISP-02 ", location="Office"
    )
    assert edited.tag == "DISP-02" and edited.maintenance_due_on == LATER
    retired = services.retire(**_change(manager, edited), reason="Moved to another office.")
    assert retired.retired_by == manager and retired.retired_at
    assert selectors.assets(custodian).get() == retired
    assert not selectors.can_record(manager, asset)
    with pytest.raises(ValidationError, match="retired"):
        _record(manager, retired)
    with pytest.raises(ValidationError, match="retired"):
        _correct(custodian, retired, event)
    with pytest.raises(ValidationError, match="retired"):
        services.edit(**_change(manager, retired), name="Office printer", reason=REASON)
    saved = history.read_history(custodian, "equipment", asset.pk)
    assert not saved.incomplete and len(saved.revisions) == retired.revision == 5
    assert saved.revisions[2].reason == REASON
    assert saved.revisions[4].reason == retired.retirement_reason
    assert ("Office report A", "Office report B") in {
        (change.before, change.after) for change in saved.compare(2, 3)
    }
    rows = AuditEvent.objects.filter(object_type="equipment.asset", object_id=str(asset.pk))
    assert list(rows.values_list("actor_id", flat=True)) == [
        manager.pk,
        custodian.pk,
        manager.pk,
        manager.pk,
        manager.pk,
    ]
    assert rows.get(action="equipment.event_corrected").reason == REASON


def test_events_are_ordered_per_kind_and_do_not_replace_unrelated_dates(asset, custodian, manager):
    first = _record(custodian, asset)
    with pytest.raises(ValidationError, match="previous"):
        _record(manager, first.asset, occurred_on=DAY - timedelta(days=1))
    other = _record(
        manager,
        first.asset,
        kind=Kind.CALIBRATION,
        occurred_on=DAY - timedelta(days=1),
        next_due_on=LATER,
    )
    assert other.asset.maintenance_due_on == NEXT
    latest = _record(custodian, other.asset, next_due_on=NEXT)
    with pytest.raises(ValidationError, match="next event"):
        _correct(manager, latest.asset, first, occurred_on=DAY + timedelta(days=1))
    with pytest.raises(ValidationError, match="previous"):
        _correct(custodian, latest.asset, latest, occurred_on=DAY - timedelta(days=1))
    # Even with identical dates, the later entry owns the schedule.
    old = _correct(custodian, latest.asset, first, next_due_on=LATER)
    assert old.asset.maintenance_due_on == NEXT
    current = _correct(manager, old.asset, latest, next_due_on=None)
    assert current.asset.maintenance_due_on is None and current.asset.calibration_due_on == LATER
    override = services.edit(
        **_change(manager, current.asset), reason=REASON, maintenance_due_on=NEXT
    )
    fixed = _correct(manager, override, current, next_due_on=LATER)
    assert fixed.asset.maintenance_due_on == NEXT
    cleared = _record(manager, fixed.asset, next_due_on=None)
    assert cleared.asset.maintenance_due_on is None and cleared.asset.calibration_due_on == LATER


def test_tag_and_laboratory_checks_apply_on_both_writes(asset, manager, custodian):
    laboratory = PerformingLaboratory.objects.create(name="North", code="NORTH")
    details = dict(actor=manager, name="Office printer", custodian=custodian)
    for tag in (" ", "disp-01", "eq-000001", "EQ-1111111", "x" * 65, "A\nB"):
        with pytest.raises(ValidationError, match="tag"):
            services.create(**details, tag=tag)
    second = services.create(**details, tag="Office", laboratory=laboratory)
    laboratory.is_active = False
    laboratory.save()
    with pytest.raises(ValidationError, match="tag"):
        services.edit(**_change(manager, second), tag="DISP-01", reason=REASON)
    with pytest.raises(ValidationError, match="laboratory"):
        services.edit(**_change(manager, asset), laboratory=laboratory, reason=REASON)
    with pytest.raises(ValidationError, match="laboratory"):
        services.create(**details, tag="Office 2", laboratory=laboratory)
    updated = services.edit(
        **_change(manager, second), reason=REASON, laboratory=laboratory, name="North printer"
    )
    assert updated.laboratory == laboratory
    services.retire(**_change(manager, asset), reason=REASON)
    with pytest.raises(ValidationError, match="already in use"):
        services.create(**details, tag="disp-01")


def test_current_staff_and_module_scope_apply_to_queries_and_history(
    asset, equipment_enabled, manager, custodian, make_user
):
    client = Client.objects.create(name="Office")
    for person in (
        make_user("portal", "admin", client=client),
        make_user("no_role", is_superuser=True),
        make_user("inactive", "supervisor", is_active=False),
        make_user("automated", "admin", is_machine=True, is_active=False),
    ):
        assert not selectors.can_manage(person) and not selectors.can_read(person)
        assert not selectors.assets(person).exists()
        with pytest.raises(Http404):
            history.read_history(person, "equipment", asset.pk)
        with pytest.raises(PermissionDenied):
            _record(person, asset)
        with pytest.raises(ValidationError, match="custodian"):
            services.edit(**_change(manager, asset), custodian=person, reason=REASON)

    pending = selectors.assets(custodian)
    custodian.groups.clear()
    assert not pending.exists() and not selectors.can_record(custodian, asset)
    with pytest.raises(PermissionDenied):
        _record(custodian, asset)
    pending = selectors.assets(manager)
    equipment_enabled.is_enabled = False
    equipment_enabled.save()
    assert not pending.exists() and not selectors.can_manage(manager)
    with pytest.raises(Http404):
        history.read_history(manager, "equipment", asset.pk)
    with pytest.raises(ModuleOff):
        services.retire(**_change(manager, asset), reason=REASON)


def test_only_unrestricted_managers_manage_and_only_current_custodian_can_also_record(
    asset, manager, custodian, make_user
):
    replacement = make_user("new_custodian", "client_services")
    admin = make_user("admin", "admin")
    assert selectors.can_manage(admin)
    RegionPolicy.objects.create(is_enabled=True)
    for actor in (admin, manager, replacement, custodian):
        assert selectors.assets(actor).get() == asset
        assert not selectors.can_manage(actor)
        with pytest.raises(PermissionDenied):
            services.retire(**_change(actor, asset), reason=REASON)
        with pytest.raises(PermissionDenied):
            services.create(actor=actor, tag="OTHER", name="Office printer", custodian=custodian)
    with pytest.raises(PermissionDenied):
        _record(manager, asset)
    event = _record(custodian, asset)
    RegionGrant.objects.create(user=manager, region=None, granted_by=admin)
    assert selectors.can_manage(manager)
    changed = services.edit(**_change(manager, event.asset), reason=REASON, custodian=replacement)
    assert not selectors.can_record(custodian, asset)
    assert selectors.can_record(replacement, asset)
    with pytest.raises(PermissionDenied):
        _correct(custodian, event.asset, event, note="Updated")
    _correct(replacement, changed, event, note="Updated")


def test_invalid_or_unchanged_details_commit_nothing(asset, manager):
    for changes in (
        {"kind": "unknown"},
        {"occurred_on": timezone.localdate() + timedelta(days=2)},
        {"occurred_on": timezone.now()},
        {"note": " "},
        {"note": "x" * 2001},
        {"next_due_on": DAY},
        {"next_due_on": "2030-01-01"},
    ):
        with pytest.raises(ValidationError):
            _record(manager, asset, **changes)
    with pytest.raises(ValidationError, match="Change at least"):
        services.edit(**_change(manager, asset), name=asset.name, reason=REASON)
    with pytest.raises(ValidationError, match="reason"):
        services.retire(**_change(manager, asset), reason=" ")
    event = _record(manager, asset)
    with pytest.raises(ValidationError, match="Change at least"):
        _correct(manager, event.asset, event)
    with pytest.raises(ValidationError, match="reason"):
        _correct(manager, event.asset, event, reason="", note="Changed")
    with pytest.raises(ValidationError, match="changed"):
        services.edit(**_change(manager, asset), reason=REASON, location="Office")
    with pytest.raises(ValidationError, match="changed"):
        services.retire(actor=manager, asset=asset, expected_revision=True, reason=REASON)
    other = services.create(actor=manager, tag="Office", name="Office printer", custodian=manager)
    with pytest.raises(Http404):
        _correct(manager, other, event, note="Changed")
    assert RecordRevision.objects.filter(family="equipment", record_id=asset.pk).count() == 2
    assert asset.events.get().note == event.note


def test_missing_audit_rolls_back_event_and_schedule(asset, manager, monkeypatch):
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="No change event"):
        _record(manager, asset)
    asset.refresh_from_db()
    assert not Event.objects.exists()
    assert asset.revision == 1 and asset.maintenance_due_on is None


def test_database_guards_enforce_history_identity_and_retirement(asset, manager, custodian):
    assets = Asset.objects.filter(pk=asset.pk)
    with pytest.raises(DatabaseError, match="Keep equipment"), transaction.atomic():
        assets.delete()
    event = _record(custodian, asset)
    events = Event.objects.filter(pk=event.pk)
    with pytest.raises(DatabaseError, match="Keep equipment"), transaction.atomic():
        events.delete()
    with pytest.raises(DatabaseError, match="revision"), transaction.atomic():
        assets.update(name="Overwritten")
    with pytest.raises(DatabaseError, match="authorship"), transaction.atomic():
        assets.update(revision=3, created_by=custodian)
    with pytest.raises(DatabaseError, match="new revision"), transaction.atomic():
        events.update(revision=2, note="Overwritten")
    with pytest.raises(DatabaseError, match="identity"), transaction.atomic():
        assets.update(revision=3)
        events.update(revision=2, kind=Kind.CALIBRATION)
    with pytest.raises(DatabaseError, match="date order"), transaction.atomic():
        assets.update(revision=3)
        Event.objects.create(
            asset=asset,
            kind=event.kind,
            occurred_on=DAY - timedelta(days=1),
            note="Earlier report",
            recorded_by=manager,
        )
    with pytest.raises(DatabaseError, match="equipment_event_details"), transaction.atomic():
        assets.update(revision=3)
        events.update(revision=2, next_due_on=DAY)
    with pytest.raises(DatabaseError, match="Missing equipment history"), transaction.atomic():
        assets.update(revision=3)
        events.update(revision=2, note="Overwritten")
        connection.cursor().execute("SET CONSTRAINTS equipment_revision IMMEDIATE")
    services.retire(**_change(manager, event.asset), reason=REASON)
    with pytest.raises(DatabaseError, match="retired"), transaction.atomic():
        assets.update(revision=4, tag="Changed")
    assert events.get().note == event.note


@pytest.mark.django_db(transaction=True)
def test_simultaneous_event_writers_commit_one_revision(asset, manager, custodian):
    ready = Barrier(2)

    def submit(actor):
        try:
            ready.wait(timeout=10)
            return _record(actor, asset).pk
        except ValidationError as exc:
            assert "changed" in str(exc)
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(submit, (manager, custodian), timeout=20))
    assert set(results) == {asset.events.get().pk, None}
    asset.refresh_from_db()
    assert asset.revision == 2
    assert RecordRevision.objects.filter(family="equipment", record_id=asset.pk).count() == 2
    assert AuditEvent.objects.filter(action="equipment.event_recorded").count() == 1
