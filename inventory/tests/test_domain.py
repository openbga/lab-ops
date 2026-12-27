"""Exact balances, attribution and current access on PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from threading import Barrier

import pytest
from django.contrib.auth.models import AnonymousUser, Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import User
from clients.models import Client
from core.models import AuditEvent, LabModule
from core.modules import ModuleOff
from inventory import services
from inventory.models import MAXIMUM, Item, ItemEdit, Lot, Movement, MovementKind
from jobs.models import JobSettings
from locations.models import PerformingLaboratory, Region
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db


def _staff(name, role="supervisor", **kwargs):
    actor = User.objects.create_user(name, email=f"{name}@example.invalid", **kwargs)
    if role:
        actor.groups.add(Group.objects.get_or_create(name=role)[0])
    return actor


@pytest.fixture
def module():
    return LabModule.objects.create(key="inventory", is_enabled=True, revision=1)


@pytest.fixture
def manager(module):
    return _staff("inventory_manager")


@pytest.fixture
def lab():
    return PerformingLaboratory.objects.create(code="INV", name="Example store")


def _item(actor, laboratory, **fields):
    details = {"code": "MAT-01", "name": "Bench mat", "unit": "m", "minimum": 2} | fields
    return services.create_item(actor=actor, laboratory=laboratory, **details)


@pytest.fixture
def item(manager, lab):
    return _item(manager, lab)


def _receive(actor, item, **fields):
    details = {"number": "A42", "location": "Shelf B", "quantity": 5} | fields
    return services.receive_lot(actor=actor, item_id=item.pk, **details)


@pytest.fixture
def lot(manager, item):
    return _receive(manager, item)


def _change(actor, lot, quantity=1, **kwargs):
    return {
        "actor": actor,
        "lot_id": lot.pk,
        "revision": lot.revision,
        "quantity": quantity,
    } | kwargs


def _edit_item(actor, item, **kwargs):
    changes = {
        "revision": item.revision,
        "name": "Bench liner",
        "minimum": None,
        "reason": "Corrected the label.",
    } | kwargs
    return services.edit_item(actor=actor, item_id=item.pk, **changes)


def _edit_lot(actor, lot, **kwargs):
    changes = {
        "revision": lot.revision,
        "location": "Shelf C",
        "expires_on": None,
        "reason": "Corrected the shelf.",
    } | kwargs
    return services.edit_lot(actor=actor, lot_id=lot.pk, **changes)


def test_item_edits_keep_both_values_and_reassess_the_minimum(manager, lot):
    admin = _staff("inventory_admin", "admin")
    original = lot.item
    first = _edit_item(manager, original)
    assert first.revision == 2 and first.minimum is None and first.name == "Bench liner"
    with pytest.raises(ValidationError, match="item changed"):
        _edit_item(admin, original, minimum=0)
    updated = _edit_item(admin, first, minimum=Decimal("5.0001"), reason="  New minimum. ")
    assert updated.revision == 3 and updated.created_by == manager
    current = services.annotated_items(manager).get(pk=original.pk)
    assert current.low and current.available == lot.balance
    second, initial = services.visible_item_edits(manager).filter(item=current)
    assert (initial.previous_name, initial.previous_minimum) == (original.name, original.minimum)
    assert (initial.name, initial.minimum) == (first.name, first.minimum)
    assert (second.previous_name, second.previous_minimum) == (first.name, first.minimum)
    assert (second.name, second.minimum) == (updated.name, updated.minimum)
    assert second.actor == admin and initial.actor == manager
    assert second.reason == "New minimum."
    event = AuditEvent.objects.get(action="inventory.item_edited", after__edit=second.pk)
    assert event.actor == admin and event.reason == second.reason
    assert event.before == {"revision": 2} and event.after["revision"] == updated.revision
    assert lot.movements.count() == 1


def test_lot_edit_invalidates_old_stock_forms_and_keeps_the_full_history(manager, lot):
    yesterday = services.today() - timedelta(days=1)
    expired = _edit_lot(manager, lot, expires_on=yesterday, reason="Reviewed the box.")
    assert expired.revision == 2 and expired.balance == lot.balance
    assert services.annotated_items(manager).get().available == 0
    with pytest.raises(ValidationError, match="expired"):
        services.issue_stock(**_change(manager, expired))
    for method in (services.receive_stock, services.issue_stock, services.recount_stock):
        with pytest.raises(ValidationError, match="changed"):
            method(**_change(manager, lot, reason="Old form."))
    corrected = _edit_lot(manager, expired, reason="The printed date was for another lot.")
    assert services.annotated_items(manager).get().available == 5
    issued = services.issue_stock(**_change(manager, corrected, 1))
    assert issued.revision == 4 and issued.balance == 4
    with pytest.raises(ValidationError, match="changed"):
        _edit_lot(manager, corrected, location="Earlier shelf")
    edits = services.visible_movements(manager).filter(lot=lot, kind=MovementKind.EDIT)
    first, second = edits.order_by("revision")
    assert (first.previous_location, first.previous_expires_on) == (lot.location, None)
    assert (first.location, first.expires_on) == (expired.location, yesterday)
    assert (second.previous_location, second.previous_expires_on) == (expired.location, yesterday)
    assert (second.location, second.expires_on) == (expired.location, None)
    assert second.balance == first.balance == 5 and first.delta == second.delta == 0
    event = AuditEvent.objects.get(action="inventory.lot_edited", after__movement=first.pk)
    assert event.actor == first.actor == manager and event.reason == first.reason
    assert event.before == {"revision": 1} and event.after["revision"] == first.revision


def test_edits_require_an_actual_change_and_a_valid_reason(manager, item, lot):
    for reason in ("  ", None, "x" * 1001):
        with pytest.raises(ValidationError, match="reason"):
            _edit_item(manager, item, reason=reason)
        with pytest.raises(ValidationError, match="reason"):
            _edit_lot(manager, lot, reason=reason)
    for name in (item.name, "Bench  mat"):
        with pytest.raises(ValidationError, match="at least one"):
            _edit_item(manager, item, name=name, minimum=item.minimum)
    for location in (lot.location, "Shelf\tB"):
        with pytest.raises(ValidationError, match="at least one"):
            _edit_lot(manager, lot, location=location)
    with pytest.raises(ValidationError, match="changed"):
        _edit_item(manager, item, revision=True)
    with pytest.raises(ValidationError, match="minimum"):
        _edit_item(manager, item, minimum=Decimal("0.00001"))
    with pytest.raises(ValidationError, match="location"):
        _edit_lot(manager, lot, location=" ")
    with pytest.raises(ValidationError, match="expires_on"):
        _edit_lot(manager, lot, expires_on=timezone.now())
    assert not item.edits.exists() and lot.movements.count() == 1


def test_receipts_issues_and_recounts_keep_exact_amounts_and_record_the_actor(manager, lot):
    admin = _staff("inventory_admin", "admin")
    assert lot.item.created_by == manager
    with localcontext() as context:
        context.prec = 3
        lot = services.receive_stock(**_change(manager, lot, Decimal("1.0001")))
        lot = services.issue_stock(**_change(admin, lot, Decimal("0.125")))
    reason = "Counted an open roll."
    lot = services.recount_stock(**_change(admin, lot, 2, reason=f"  {reason} "))
    lot = services.recount_stock(**_change(manager, lot, 2, reason="Confirmed."))
    lot = services.issue_stock(**_change(manager, lot, 2))
    assert lot.balance == 0 and lot.revision == 6
    movements = list(lot.movements.order_by("revision"))
    assert [(m.revision, m.kind, m.delta, m.balance, m.actor_id) for m in movements] == [
        (1, MovementKind.RECEIPT, 5, 5, manager.pk),
        (2, MovementKind.RECEIPT, Decimal("1.0001"), Decimal("6.0001"), manager.pk),
        (3, MovementKind.ISSUE, Decimal("-0.125"), Decimal("5.8751"), admin.pk),
        (4, MovementKind.RECOUNT, Decimal("-3.8751"), 2, admin.pk),
        (5, MovementKind.RECOUNT, 0, 2, manager.pk),
        (6, MovementKind.ISSUE, -2, 0, manager.pk),
    ]
    assert movements[3].reason == reason
    item_event = AuditEvent.objects.get(action="inventory.item_created")
    assert item_event.actor == manager and item_event.object_id == str(lot.item_id)
    events = AuditEvent.objects.filter(object_type="inventory.lot", object_id=str(lot.pk))
    assert events.count() == len(movements)
    for m in movements:
        event = events.get(after__movement=m.pk)
        assert event.action == f"inventory.{m.kind}" and event.actor == m.actor
        assert event.reason == m.reason
        assert event.after["revision"] == m.revision
        assert event.before == ({"revision": m.revision - 1} if m.revision > 1 else {})


def test_alerts_use_available_stock_expiry_boundaries_and_nonempty_lots(
    manager, item, lab, monkeypatch
):
    day = date(2026, 12, 27)
    monkeypatch.setattr(services, "today", lambda: day)
    unset = _item(manager, lab, code="UNSET", minimum=None)
    empty = _item(manager, lab, code="EMPTY", minimum=0)
    expiring = _item(manager, lab, code="MONTH")
    later = _item(manager, lab, code="LATER")
    _receive(manager, item, expires_on=day - timedelta(days=1))
    dated = _receive(manager, item, number="A43", quantity=1, expires_on=day)
    _receive(manager, item, number="A44", quantity=1)
    _receive(manager, expiring, expires_on=day + timedelta(days=30))
    _receive(manager, later, expires_on=day + timedelta(days=31))
    for offset in (-1, 1):
        depleted = _receive(
            manager, empty, number=str(offset), expires_on=day + timedelta(days=offset)
        )
        services.recount_stock(**_change(manager, depleted, 0, reason="Shelf cleared."))

    rows = services.annotated_items(manager)
    current = rows.get(pk=item.pk)
    assert current.available == 2 and current.low and current.has_expired
    assert current.expiring and current.next_expiry == day
    assert not rows.get(pk=unset.pk).low
    assert rows.get(pk=empty.pk).low
    assert not rows.get(pk=later.pk).expiring
    assert rows.get(pk=expiring.pk).expiring
    assert rows.aggregate(
        total=Count("pk"),
        low_items=Count("pk", filter=Q(low=True)),
        expired=Count("pk", filter=Q(has_expired=True)),
        expiring_items=Count("pk", filter=Q(expiring=True)),
        empty=Count("pk", filter=Q(available=0)),
    ) == {"total": 5, "low_items": 2, "expired": 1, "expiring_items": 2, "empty": 2}
    services.issue_stock(**_change(manager, dated, Decimal("0.25")))
    monkeypatch.setattr(services, "today", lambda: day + timedelta(days=1))
    after = services.annotated_items(manager).get(pk=item.pk)
    assert after.available == 1 and after.next_expiry is None and not after.expiring
    dated.refresh_from_db()
    with pytest.raises(ValidationError, match="expired"):
        services.issue_stock(**_change(manager, dated, Decimal("0.25")))
    services.recount_stock(**_change(manager, dated, 0, reason="Removed expired stock."))


def test_expiry_uses_deployment_date_not_readers_calendar(settings, monkeypatch):
    settings.TIME_ZONE = "America/New_York"
    now = datetime(2026, 12, 27, 3, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: now)
    with timezone.override("Asia/Tokyo"):
        assert services.today() == date(2026, 12, 26)


def test_lot_order_puts_usable_stock_first_even_with_older_history(manager, item):
    day = services.today()
    spent = _receive(manager, item, number="Empty", expires_on=day - timedelta(days=10))
    services.recount_stock(**_change(manager, spent, 0, reason="Shelf cleared."))
    _receive(manager, item, number="Expired", expires_on=day - timedelta(days=1))
    _receive(manager, item, number="Undated")
    _receive(manager, item, number="Later", expires_on=day + timedelta(days=10))
    _receive(manager, item, number="Today", expires_on=day)
    numbers = services.visible_lots(manager).filter(item=item).values_list("number", flat=True)
    assert list(numbers) == ["Today", "Later", "Undated", "Expired", "Empty"]


def test_codes_and_lot_numbers_are_unique_within_their_parent(manager, lab, item, lot):
    with pytest.raises(ValidationError, match="item code"):
        _item(manager, lab, code=" mat-01 ")
    with pytest.raises(ValidationError, match="number"):
        _receive(manager, item, number=" a42 ")
    spaced = _item(manager, lab, code="MAT  02")
    assert spaced.code == "MAT 02"
    with pytest.raises(ValidationError, match="item code"):
        _item(manager, lab, code="mat 02")
    assert _receive(manager, spaced, number="A   43").number == "A 43"
    with pytest.raises(ValidationError, match="number"):
        _receive(manager, spaced, number="a 43")
    other = PerformingLaboratory.objects.create(code="EXT", name="Second example")
    other_item = _item(manager, other)
    _receive(manager, other_item)
    assert services.annotated_items(manager).get(pk=other_item.pk).available == lot.balance


@pytest.mark.parametrize(
    "invalid", [True, 1.1, "1", -1, Decimal("NaN"), Decimal("Infinity"), Decimal(".00001"), 10**10]
)
def test_bad_quantities_do_not_create_or_change_stock(manager, lab, lot, invalid):
    with pytest.raises(ValidationError) as field:
        _item(manager, lab, code="OTHER", minimum=invalid)
    assert "minimum" in field.value.message_dict
    with pytest.raises(ValidationError) as field:
        _receive(manager, lot.item, number="OTHER", quantity=invalid)
    assert "quantity" in field.value.message_dict
    with pytest.raises(ValidationError):
        services.recount_stock(**_change(manager, lot, invalid, reason="Physical count."))
    assert Movement.objects.count() == 1 and Item.objects.count() == Lot.objects.count() == 1


def test_empty_stale_and_overdrawn_changes_are_refused(manager, lot):
    with pytest.raises(ValidationError, match="greater than zero"):
        _receive(manager, lot.item, quantity=0)
    for method in (services.issue_stock, services.receive_stock):
        with pytest.raises(ValidationError, match="greater than zero"):
            method(**_change(manager, lot, 0))
    with pytest.raises(ValidationError, match="maximum"):
        services.receive_stock(**_change(manager, lot, MAXIMUM))
    with pytest.raises(ValidationError, match="exceeds"):
        services.issue_stock(**_change(manager, lot, lot.balance + Decimal("0.0001")))
    for invalid in (None, "", "  ", "x" * 1001, "x\x00"):
        with pytest.raises(ValidationError) as field:
            services.recount_stock(**_change(manager, lot, 0, reason=invalid))
        assert "reason" in field.value.message_dict
    for revision in (True, 0, 2, None, "1"):
        with pytest.raises(ValidationError, match="changed"):
            services.receive_stock(**_change(manager, lot, revision=revision))
    assert lot.movements.count() == 1
    services.issue_stock(**_change(manager, lot))
    with pytest.raises(ValidationError, match="changed"):
        services.recount_stock(**_change(manager, lot, reason="Old count."))
    assert lot.movements.count() == 2


def test_text_date_and_laboratory_validation(manager, lab, item):
    for field, value in (("code", ""), ("unit", " "), ("name", "x\ny"), ("name", "x" * 161)):
        with pytest.raises(ValidationError) as error:
            _item(manager, lab, **{field: value})
        assert field in error.value.message_dict
    for field, value in (("number", " "), ("location", "x\x00"), ("expires_on", timezone.now())):
        with pytest.raises(ValidationError) as error:
            _receive(manager, item, **{field: value})
        assert field in error.value.message_dict
    with pytest.raises(ValidationError, match="active"):
        _item(manager, None)
    lot = _receive(manager, item)
    PerformingLaboratory.objects.filter(pk=lab.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="active"):
        _item(manager, lab, code="LATE")
    with pytest.raises(ValidationError, match="inactive"):
        _receive(manager, item, number="LATE")
    with pytest.raises(ValidationError, match="inactive"):
        services.issue_stock(**_change(manager, lot))
    with pytest.raises(ValidationError, match="inactive"):
        _edit_item(manager, item)
    with pytest.raises(ValidationError, match="inactive"):
        _edit_lot(manager, lot)
    assert services.visible_lots(manager).get() == lot


@pytest.mark.parametrize("role", ["client_services", "account_manager", "technical"])
def test_other_staff_can_only_read(role, lot):
    actor = _staff("inventory_reader", role)
    assert services.can_read(actor) and not services.can_manage(actor)
    assert services.visible_items(actor).get() == lot.item
    assert services.visible_lots(actor).get() == lot
    assert services.visible_movements(actor).get().lot_id == lot.pk
    with pytest.raises(PermissionDenied):
        _item(actor, lot.item.laboratory, code="EXTRA")
    with pytest.raises(PermissionDenied):
        _receive(actor, lot.item, number="OTHER")
    with pytest.raises(PermissionDenied):
        services.issue_stock(**_change(actor, lot))
    with pytest.raises(PermissionDenied):
        _edit_item(actor, lot.item)
    with pytest.raises(PermissionDenied):
        _edit_lot(actor, lot)


def test_account_and_regional_checks_use_current_state(manager, lot):
    portal = Client.objects.create(name="Example client", account_number="INVCL")
    jobs = _staff("jobs")
    JobSettings.objects.create(system_account=jobs)
    for user in (
        None,
        AnonymousUser(),
        _staff("portal", client=portal),
        _staff("superuser", role=None, is_staff=True, is_superuser=True),
        _staff("inactive", is_active=False),
        jobs,
    ):
        assert not services.can_read(user) and not services.can_manage(user)
        with pytest.raises(PermissionDenied):
            services.visible_lots(user)
        with pytest.raises(PermissionDenied):
            services.receive_stock(**_change(user, lot))
    items = services.annotated_items(manager)
    lots = services.visible_lots(manager)
    movements = services.visible_movements(manager)
    _edit_item(manager, lot.item)
    edits = services.visible_item_edits(manager)
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(
        user=manager, granted_by=manager, region=Region.objects.create(name="East")
    )
    assert (
        not items.exists() and not lots.exists() and not movements.exists() and not edits.exists()
    )
    with pytest.raises(PermissionDenied):
        _edit_lot(manager, lot)
    with pytest.raises(PermissionDenied):
        services.issue_stock(**_change(manager, lot))
    grant = RegionGrant.objects.create(user=manager, granted_by=manager)
    assert items.exists() and lots.exists() and movements.exists() and edits.exists()
    grant.ends_at = timezone.now() - timedelta(days=1)
    grant.save()
    assert not services.can_read(manager) and not lots.exists()
    RegionPolicy.objects.update(is_enabled=False)
    manager.groups.clear()
    assert not movements.exists()
    with pytest.raises(PermissionDenied):
        services.recount_stock(**_change(manager, lot, reason="Old form."))


def test_switch_hides_existing_querysets_and_prevents_writes(module, manager, lot):
    rows = services.visible_lots(manager)
    module.is_enabled = False
    module.save()
    assert not rows.exists() and not services.can_read(manager)
    with pytest.raises(ModuleOff):
        services.visible_movements(manager)
    with pytest.raises(ModuleOff):
        services.issue_stock(**_change(manager, lot))
    with pytest.raises(ModuleOff):
        _edit_item(manager, lot.item)
    with pytest.raises(ModuleOff):
        _edit_lot(manager, lot)
    module.is_enabled = True
    module.save()
    assert rows.get().balance == 5


def test_failed_audit_rolls_back_every_change(manager, lot, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("Cannot append an audit event.")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="audit"):
        _item(manager, lot.item.laboratory, code="EXTRA")
    with pytest.raises(RuntimeError, match="audit"):
        _receive(manager, lot.item, number="EXTRA")
    with pytest.raises(RuntimeError, match="audit"):
        services.issue_stock(**_change(manager, lot))
    with pytest.raises(RuntimeError, match="audit"):
        _edit_item(manager, lot.item)
    with pytest.raises(RuntimeError, match="audit"):
        _edit_lot(manager, lot)
    lot.refresh_from_db()
    assert lot.item.revision == 1 and not lot.item.edits.exists()
    assert lot.revision == 1 and lot.balance == 5
    assert Item.objects.count() == Lot.objects.count() == Movement.objects.count() == 1


def test_database_preserves_identity_and_requires_matching_movements(manager, lot):
    items = Item.objects.filter(pk=lot.item_id)
    lots = Lot.objects.filter(pk=lot.pk)
    movements = Movement.objects.filter(lot=lot)
    for rows in (items, lots, movements):
        with pytest.raises(DatabaseError), transaction.atomic():
            rows._raw_delete(rows.db)
    with pytest.raises(DatabaseError, match="identity"), transaction.atomic():
        items.update(revision=2, name="New name", unit="packs")
    with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
        movements.update(delta=9, balance=9)
    with pytest.raises(DatabaseError, match="identity"), transaction.atomic():
        lots.update(revision=2, number="B43")
    with pytest.raises(DatabaseError, match="revision"), transaction.atomic():
        lots.update(revision=3)
    with pytest.raises(DatabaseError, match="needs its movement"), transaction.atomic():
        lots.update(revision=2, balance=1)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS inventory_lot_balance IMMEDIATE")
    details = {"actor": manager, "lot": lot, "revision": 2, "kind": "issue", "balance": 1}
    with pytest.raises(DatabaseError, match="current lot revision"), transaction.atomic():
        Movement.objects.create(**details, delta=-4)
    with pytest.raises(DatabaseError, match="previous balance"), transaction.atomic():
        lots.update(revision=2, balance=1)
        Movement.objects.create(**details, delta=-2)
    with pytest.raises(DatabaseError, match="inventory_movement_details"), transaction.atomic():
        lots.update(revision=2, balance=1)
        Movement.objects.create(**(details | {"kind": "recount"}), delta=-4, reason=" ")
    with pytest.raises(DatabaseError, match="inventory_lot_details"), transaction.atomic():
        lots.update(revision=2, balance=-1)
    assert lots.get().balance == 5 and movements.count() == 1


def test_migration_will_not_discard_inventory_history(item):
    with pytest.raises(IrreversibleError, match="Inventory records exist"), transaction.atomic():
        MigrationExecutor(connection).migrate([("inventory", None)])
    assert Item.objects.get() == item


def test_postgresql_requires_exact_item_and_lot_edits(manager, item, lot):
    items = Item.objects.filter(pk=item.pk)
    edit = {
        "item": item,
        "revision": 2,
        "name": "Other label",
        "minimum": None,
        "previous_name": item.name,
        "previous_minimum": item.minimum,
        "actor": manager,
        "reason": "Checked the label.",
    }
    with pytest.raises(DatabaseError, match="current item revision"), transaction.atomic():
        ItemEdit.objects.create(**edit)
    with pytest.raises(DatabaseError, match="matching edit"), transaction.atomic():
        items.update(revision=2, name="Different", minimum=None)
        ItemEdit.objects.create(**edit)
        connection.check_constraints()
    with pytest.raises(DatabaseError, match="matching edit"), transaction.atomic():
        items.update(revision=2, name=edit["name"], minimum=None)
        ItemEdit.objects.create(**(edit | {"previous_minimum": None}))
        connection.check_constraints()
    _edit_item(manager, item)
    for attempt in (lambda: item.edits.update(reason="Changed"), item.edits.all().delete):
        with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
            attempt()

    lots = Lot.objects.filter(pk=lot.pk)
    details = {
        "lot": lot,
        "revision": 2,
        "kind": MovementKind.EDIT,
        "balance": lot.balance,
        "delta": 0,
        "previous_location": lot.location,
        "location": "Shelf C",
        "actor": manager,
        "reason": "Shelf changed.",
    }
    with pytest.raises(DatabaseError, match="matching edit"), transaction.atomic():
        lots.update(revision=2, location="Shelf D")
        Movement.objects.create(**details)
        connection.check_constraints()
    with pytest.raises(DatabaseError, match="matching edit"), transaction.atomic():
        lots.update(revision=2, location="Shelf C")
        Movement.objects.create(**(details | {"previous_expires_on": services.today()}))
        connection.check_constraints()
    with pytest.raises(DatabaseError, match="inventory_movement_details"), transaction.atomic():
        lots.update(revision=2, location="Shelf C", balance=4)
        Movement.objects.create(**(details | {"delta": -1, "balance": 4}))
    assert lots.get().revision == 1 and item.edits.count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["first_receipt", "issue", "edit_or_issue"])
def test_simultaneous_submissions_commit_once(manager, item, action):
    lot = _receive(manager, item) if action != "first_receipt" else None
    ready = Barrier(2)

    def submit(edit):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
            ready.wait(timeout=10)
            if edit:
                return _edit_lot(manager, lot, expires_on=services.today() - timedelta(days=1)).pk
            if lot:
                return services.issue_stock(**_change(manager, lot, 4)).pk
            return _receive(manager, item).pk
        except ValidationError as error:
            if lot:
                assert error.code == "stale"
            else:
                assert "number" in error.message_dict
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(submit, flag) for flag in (False, action == "edit_or_issue")]
        outcomes = [job.result(timeout=20) for job in attempts]
    saved = Lot.objects.get()
    assert set(outcomes) == {saved.pk, None}
    if saved.expires_on:
        assert action == "edit_or_issue" and saved.balance == 5
        assert saved.movements.get(revision=2).kind == MovementKind.EDIT
    else:
        assert saved.balance == (1 if lot else 5)
    expected = 2 if lot else 1
    assert saved.movements.count() == expected
    assert AuditEvent.objects.filter(object_type="inventory.lot").count() == expected
