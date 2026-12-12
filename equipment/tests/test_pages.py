"""Register, event and retirement pages, including direct requests and stale forms."""

from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from equipment import services
from equipment.models import Asset, Kind
from locations.models import PerformingLaboratory
from region_access.models import RegionPolicy

pytestmark = pytest.mark.django_db


def url(name, *args):
    return reverse(f"equipment:{name}", args=args)


def test_create_edit_and_keep_input_on_failed_save(client, equipment_enabled, manager, custodian):
    client.force_login(manager)
    create = url("create")
    assert b"No current equipment" in client.get(url("list")).content
    assert reverse("lookup", args=["equipment-custodians"]).encode() in client.get(create).content
    lab = PerformingLaboratory.objects.create(name="Example office", code="EX")
    details = {
        "tag": "OFF-01",
        "name": "Office printer",
        "custodian": custodian.pk,
        "laboratory": lab.pk,
        "location": "Front desk",
        "manufacturer": "Example",
        "model": "V2",
        "serial_number": "0010",
        "calibration_due_on": "2025-03-04",
        "maintenance_due_on": "2025-04-10",
    }
    response = client.post(create, details, headers={"X-VR-Form": "1"})
    asset = Asset.objects.get()
    detail = url("detail", asset.pk)
    assert response.status_code == 204
    assert response["HX-Redirect"] == detail
    duplicate = client.post(create, {**details, "tag": "off-01"})
    assert "tag" in duplicate.context["form"].errors
    assert b"Front desk" in duplicate.content

    lab.is_active = False
    lab.save()
    assert "laboratory" in client.post(create, {**details, "tag": "OFF-02"}).context["form"].errors
    edit = url("edit", asset.pk)
    initial = client.get(edit).context["form"]
    assert initial["custodian"].value() == custodian.pk
    assert initial["laboratory"].value() == lab.pk
    assert initial["calibration_due_on"].value() == date(2025, 3, 4)
    change = {**details, "location": "Reception", "expected_revision": 1}
    assert "reason" in client.post(edit, change).context["form"].errors
    change["reason"] = "Moved to another desk."
    assert client.post(edit, change).url == detail
    stale = client.post(edit, {**change, "location": "Dispatch office"})
    assert stale.context["form"].non_field_errors()
    assert b"Dispatch office" in stale.content
    assert stale.context["form"]["expected_revision"].value() == "1"
    page = client.get(detail)
    assert b"Reception" in page.content
    assert b"Moved to another desk." in page.content
    assert b"Dispatch office" not in page.content
    assert reverse("record_history:detail", args=["equipment", asset.pk]).encode() in page.content


def test_register_filters_search_sort_and_retirement(client, manager, asset, make_user):
    asset.custodian.first_name = "Avery"
    asset.custodian.save(update_fields=["first_name"])
    today = timezone.localdate(timezone=timezone.get_default_timezone())
    lab = PerformingLaboratory.objects.create(name="Example branch", code="EX")
    other = services.create(
        actor=manager,
        name="Office printer",
        tag="ABC-001",
        serial_number="SN-001",
        location="Reception",
        laboratory=lab,
        custodian=make_user("another", "technical", first_name="Zoe"),
        maintenance_due_on=today - timedelta(days=1),
        calibration_due_on=today,
    )
    client.force_login(manager)
    register = url("list")

    def rows(**filters):
        return list(client.get(register, filters).context["page_obj"])

    assert rows() == [other, asset]
    for query in (other.number.lower(), "abc", "Printer", "sn-001", "Reception"):
        assert rows(q=query) == [other]
    assert rows(show="overdue") == [other]
    assert rows(laboratory=lab.pk) == [other]
    assert rows(laboratory="organization") == [asset]
    assert rows(sort="custodian") == [asset, other]
    assert rows(sort="-laboratory") == [asset, other]
    assert rows(sort="-tag") == [asset, other]
    assert b"No items match these filters" in client.get(register, {"q": "unknown"}).content
    invalid = client.get(register, {"show": "wrong"})
    assert b"These filters cannot be applied" in invalid.content
    assert not invalid.context["page_obj"]
    detail = url("detail", other.pk)
    before = client.get(detail)
    assert b"Overdue 1 d" in before.content
    assert b"Due today" in before.content
    retire = url("retire", other.pk)
    assert "reason" in client.post(retire, {"expected_revision": 1}).context["form"].errors
    reason = "Replaced by another item."
    assert client.post(retire, {"expected_revision": 1, "reason": reason}).url == detail
    assert rows() == [asset]
    assert rows(show="retired") == [other]
    assert rows(show="any", sort="status") == [asset, other]
    assert rows(show="overdue") == []
    after = client.get(detail)
    assert reason.encode() in after.content
    assert b"Record history" in after.content
    assert b"Overdue 1 d" not in after.content
    for name in ("record", "edit", "retire"):
        assert url(name, other.pk).encode() not in after.content
    assert client.get(url("edit", other.pk)).url == detail


def test_event_corrections_are_scoped_and_keep_type(client, manager, asset, custodian):
    client.force_login(custodian)
    detail = url("detail", asset.pk)
    record = url("record", asset.pk)
    page = client.get(detail)
    assert b"No events recorded yet" in page.content
    assert record.encode() in page.content
    assert url("edit", asset.pk).encode() not in page.content
    data = {
        "expected_revision": 1,
        "kind": Kind.MAINTENANCE,
        "occurred_on": "2025-01-05",
        "note": "Report R-01",
        "next_due_on": "2025-02-10",
    }
    invalid = client.post(record, {**data, "next_due_on": data["occurred_on"]})
    assert "next_due_on" in invalid.context["form"].errors
    assert data["note"].encode() in invalid.content
    assert client.post(record, data).url == detail
    event = asset.events.get()
    correct = url("correct", asset.pk, event.pk)
    assert correct.encode() in client.get(detail).content
    form = client.get(correct).context["form"]
    assert form["expected_revision"].value() == 2
    assert form["note"].value() == data["note"]
    assert "kind" not in form.fields
    change = {**data, "expected_revision": 2, "note": "Report R-02", "kind": Kind.CALIBRATION}
    assert "reason" in client.post(correct, change).context["form"].errors
    change["reason"] = "Corrected report reference."
    other = services.create(actor=manager, name="Office printer", tag="OFF-01", custodian=custodian)
    wrong_item = url("correct", other.pk, event.pk)
    assert client.get(wrong_item).status_code == client.post(wrong_item, change).status_code == 404
    assert client.post(correct, change).url == detail
    event.refresh_from_db()
    assert event.kind == Kind.MAINTENANCE
    assert event.note == "Report R-02"
    assert change["reason"].encode() in client.get(detail).content
    stale = client.post(record, {**data, "note": "Report R-03"})
    assert stale.context["form"].non_field_errors()
    assert b"Report R-03" in stale.content
    assert asset.events.count() == 1


def test_staff_reads_and_custodian_changes(client, manager, custodian, asset, make_user):
    event = services.record(
        actor=manager,
        asset=asset,
        expected_revision=1,
        kind=Kind.CALIBRATION,
        occurred_on=date(2025, 1, 5),
        note="Report C-01",
    )
    detail = url("detail", asset.pk)
    lookup = reverse("lookup", args=["equipment-custodians"])
    manage = (url("create"), url("edit", asset.pk), url("retire", asset.pk))
    write = (url("record", asset.pk), url("correct", asset.pk, event.pk))
    reader = make_user("reader", "technical")
    RegionPolicy.objects.create(is_enabled=True)
    for actor in (reader, custodian, manager):
        client.force_login(actor)
        page = client.get(detail)
        assert "no-store" in page["Cache-Control"]
        assert event.note.encode() in page.content
        assert asset.name.encode() in client.get(url("list")).content
        assert client.get(lookup).status_code == 403
        for path in manage + (() if actor == custodian else write):
            assert f'href="{path}"'.encode() not in page.content
            assert client.get(path).status_code == client.post(path).status_code == 403

    client.force_login(custodian)
    assert client.get(write[0]).status_code == 200
    assert client.get(write[1]).status_code == 200


def test_disallowed_custodians_and_module_off(client, make_user, manager, asset, equipment_enabled):
    inactive = make_user("former", "technical", is_active=False)
    unassigned = make_user("new-account")
    portal = make_user("portal", client=Client.objects.create(name="Example client"))
    lookup = reverse("lookup", args=["equipment-custodians"])
    client.force_login(manager)
    for excluded in (inactive, unassigned, portal):
        response = client.post(
            url("create"), {"name": "Office printer", "tag": "OFF-01", "custodian": excluded.pk}
        )
        assert "custodian" in response.context["form"].errors
    assert Asset.objects.count() == 1

    paths = (
        url("list"),
        url("create"),
        url("detail", asset.pk),
        url("edit", asset.pk),
        url("retire", asset.pk),
        url("record", asset.pk),
        url("correct", asset.pk, 1),
    )
    for actor in (portal, unassigned):
        client.force_login(actor)
        for path in (*paths, lookup):
            assert client.get(path).status_code == 403

    client.force_login(manager)
    equipment_enabled.is_enabled = False
    equipment_enabled.save()
    for path in paths:
        assert client.get(path).status_code == client.post(path).status_code == 404
    assert client.get(lookup).status_code == 404
