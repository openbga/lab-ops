"""Equipment references belong to the nonconformance and require both modules."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from core.history import read_history
from core.models import AuditEvent, LabModule
from core.modules import ModuleOff
from equipment.services import retire
from nonconformance import capa_services, services
from nonconformance.models import EquipmentLink, Status

pytestmark = pytest.mark.django_db
ADDED = "Identified in the dispatch register."
REMOVED = "The register named a different item."


@pytest.fixture
def nc(manager, make_user):
    LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)
    return services.raise_nonconformance(
        actor=manager,
        owner=make_user("nc_owner", "technical"),
        title="Missing register entry",
        description="The dispatch register had a blank row.",
        severity="minor",
        source="equipment",
    )


def add(nc, asset, actor=None, reason=ADDED):
    return services.link_equipment(
        actor=actor or nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        equipment=asset.tag.lower(),
        reason=reason,
    )


def remove(nc, link, actor=None, reason=REMOVED):
    return services.unlink_equipment(
        actor=actor or nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        link=link,
        reason=reason,
    )


def test_history_keeps_the_reference_and_each_removal(nc, asset, manager):
    row = add(nc, asset)
    assert row.added_by == nc.owner
    payload = {"equipment_link_id": row.pk, "asset_id": asset.pk}
    event = AuditEvent.objects.get(action="nonconformance.equipment_linked")
    assert (event.after, event.actor, event.reason) == (payload, nc.owner, ADDED)
    with pytest.raises(ValidationError, match="changed"):
        remove(nc, row)
    nc.refresh_from_db()
    with pytest.raises(ValidationError, match="already linked"):
        add(nc, asset)
    with pytest.raises(ValidationError, match="required"):
        remove(nc, row, reason=" ")
    removed = remove(nc, row, actor=manager)
    assert removed.removed_by == manager and removed.removal_reason == REMOVED
    event = AuditEvent.objects.get(action="nonconformance.equipment_unlinked")
    assert (event.before, event.actor, event.reason) == (payload, manager, REMOVED)
    nc.refresh_from_db()
    asset.refresh_from_db()
    assert (nc.revision, asset.revision) == (3, 1)
    report = read_history(nc.owner, "nc", nc.pk)
    assert [e.reason for e in report.revisions] == ["", ADDED, REMOVED]
    changes = {change.field: change.after for change in report.compare(1, 3)}
    assert changes[f"Equipment link {row.pk} · Asset ID"] == str(asset.pk)
    assert changes[f"Equipment link {row.pk} · Removal reason"] == REMOVED
    assert add(nc, asset).pk != row.pk


def test_only_nc_workers_can_change_links(nc, asset, custodian, manager, client):
    with pytest.raises(PermissionDenied):
        add(nc, asset, actor=custodian)
    with pytest.raises(ValidationError, match="required"):
        add(nc, asset, reason=" ")
    row = add(nc, asset, actor=manager)
    nc.refresh_from_db()
    with pytest.raises(PermissionDenied):
        remove(nc, row, actor=custodian)
    client.force_login(custodian)
    html = client.get(reverse("nonconformance:detail", args=[nc.pk])).content.decode()
    assert asset.tag in html
    for url in (
        reverse("equipment:link", args=[nc.pk]),
        reverse("equipment:unlink", args=[nc.pk, row.pk]),
    ):
        assert url not in html
        assert client.get(url).status_code == 403
        assert (
            client.post(url, {"expected_revision": nc.revision, "reason": REMOVED}).status_code
            == 403
        )
    stale = nc.owner
    stale.groups.clear()
    with pytest.raises(PermissionDenied):
        remove(nc, row, actor=stale)


def test_signed_closing_survives_switch_changes_and_keeps_links(nc, asset, manager, make_user):
    nc = services.change_status(
        actor=nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        status=Status.VERIFICATION,
        reason="Ready to review.",
    )
    nc = services.record_impact(
        actor=nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        impact="none",
        impact_assessment="Only the dispatch register was affected.",
        reason="Reviewed the entry.",
    )
    nc = services.record_effectiveness(
        actor=nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        result="effective",
        note="The register is complete.",
    )
    capa_services.record_no_capa(
        actor=nc.owner, nc=nc, expected_revision=nc.revision, note="Isolated omission."
    )
    nc.refresh_from_db()
    facts = services.closing_facts(nc)
    row = add(nc, asset)
    nc.refresh_from_db()
    assert services.closing_facts(nc) == facts
    nc = services.close(
        actor=make_user("closer", "supervisor"),
        nc=nc,
        expected_revision=nc.revision,
        note="Checked the register.",
    )
    signed = read_history(manager, "nc", nc.pk)
    assert signed.signed_boundary.intact and not signed.incomplete
    LabModule.objects.filter(key="equipment").update(is_enabled=False)
    hidden = read_history(manager, "nc", nc.pk)
    assert hidden.signed_boundary == signed.signed_boundary and not hidden.incomplete
    assert ADDED not in str(hidden) and "Equipment link " not in str(hidden)
    LabModule.objects.filter(key="equipment").update(is_enabled=True)
    assert read_history(manager, "nc", nc.pk) == signed
    with pytest.raises(ValidationError, match="closed"):
        add(nc, asset)
    with pytest.raises(ValidationError, match="closed"):
        remove(nc, row)
    with pytest.raises(DatabaseError, match="open nonconformances"), transaction.atomic():
        EquipmentLink.objects.filter(pk=row.pk).update(
            removed_by=manager, removed_at=timezone.now(), removal_reason=REMOVED
        )


def test_database_guards_link_history(nc, asset, manager):
    row = add(nc, asset)
    links = EquipmentLink.objects.filter(pk=row.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        links.delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        links.update(added_by=manager)
    with pytest.raises(DatabaseError), transaction.atomic():
        links.update(removed_at=timezone.now(), removed_by=manager, removal_reason="  ")
    with pytest.raises(DatabaseError), transaction.atomic():
        EquipmentLink.objects.create(nonconformance=nc, asset=asset, added_by=manager)
    nc.refresh_from_db()
    remove(nc, row)
    with pytest.raises(DatabaseError), transaction.atomic():
        links.update(removal_reason="Changed")
    with pytest.raises(DatabaseError), transaction.atomic():
        EquipmentLink.objects.create(
            nonconformance=nc,
            asset=asset,
            added_by=manager,
            removed_at=timezone.now(),
            removed_by=manager,
            removal_reason=REMOVED,
        )


def test_forms_keep_typing_and_links_survive_retirement(nc, asset, manager, client):
    client.force_login(nc.owner)
    link_url = reverse("equipment:link", args=[nc.pk])
    nc_url = reverse("nonconformance:detail", args=[nc.pk])
    asset_url = reverse("equipment:detail", args=[asset.pk])
    assert link_url in client.get(nc_url).content.decode()
    assert "Equipment tag or number" in client.get(link_url).content.decode()
    data = {"expected_revision": nc.revision, "reason": ADDED}
    for value in ("UNKNOWN", "EQ-9999999999999999999"):
        refused = client.post(link_url, {**data, "equipment": value}).content.decode()
        assert "No equipment" in refused and value in refused and ADDED in refused
    assert client.post(link_url, {**data, "equipment": asset.number.lower()}).url == nc_url
    row = nc.equipment_links.get()
    retire(actor=manager, asset=asset, expected_revision=1, reason="Removed from the register.")
    html = client.get(nc_url).content.decode()
    assert asset_url in html and asset.tag in html and "Retired" in html
    assert nc_url in client.get(asset_url).content.decode()
    unlink_url = reverse("equipment:unlink", args=[nc.pk, row.pk])
    assert asset.number in client.get(unlink_url).content.decode()
    post = {"expected_revision": 2, "reason": REMOVED}
    assert client.post(unlink_url, post).url == nc_url
    assert nc_url not in client.get(asset_url).content.decode()
    html = client.get(nc_url).content.decode()
    assert asset_url not in html and ADDED in html and REMOVED in html
    assert client.get(unlink_url).status_code == 404
    refused = client.post(unlink_url, post).content.decode()
    assert services.STALE in refused and REMOVED in refused
    nc.refresh_from_db()
    assert add(nc, asset).asset_id == asset.pk


@pytest.mark.parametrize("module", ["equipment", "nonconformance"])
def test_either_switch_hides_both_routes_and_references(nc, asset, module, client):
    row = add(nc, asset)
    nc.refresh_from_db()
    LabModule.objects.filter(key=module).update(is_enabled=False)
    client.force_login(nc.owner)
    for url in (
        reverse("equipment:link", args=[nc.pk]),
        reverse("equipment:unlink", args=[nc.pk, row.pk]),
    ):
        assert client.get(url).status_code == 404
        assert client.post(url).status_code == 404
        assert client.get(url.rstrip("/")).status_code == 404
    with pytest.raises(ModuleOff):
        remove(nc, row)
    with pytest.raises(ModuleOff):
        add(nc, asset)
    if module == "equipment":
        html = client.get(reverse("nonconformance:detail", args=[nc.pk])).content.decode()
        assert "equipment-heading" not in html and asset.tag not in html and ADDED not in html
        report = read_history(nc.owner, "nc", nc.pk)
        assert len(report.entries) == 1
        assert not any(item.field.startswith("Equipment link ") for item in report.current)
    else:
        html = client.get(reverse("equipment:detail", args=[asset.pk])).content.decode()
        assert "nonconformances-heading" not in html and nc.number not in html


def test_wrong_parent_cannot_remove_link(nc, asset, manager, client):
    row = add(nc, asset)
    other = services.raise_nonconformance(
        actor=manager,
        title="Dispatch",
        description="Wrong entry.",
        source="equipment",
        severity="minor",
    )
    with pytest.raises(Http404):
        remove(other, row, actor=manager)
    client.force_login(manager)
    assert client.get(reverse("equipment:unlink", args=[other.pk, row.pk])).status_code == 404
