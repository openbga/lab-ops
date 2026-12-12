"""Catalog setup checks organization availability and directory scope."""

import re
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from clients.models import Client
from core.models import AuditEvent
from locations.models import Region, RegionCountry
from region_access.models import RegionGrant, RegionPolicy
from request_forms import services
from request_forms.models import Catalog

from .test_capture_consistency import other_connection

pytestmark = pytest.mark.django_db
EVERY_ORGANIZATION_FACT = re.compile(
    r"<dt>Named organizations</dt><dd>\s*Every client organization\s*</dd>"
)


@pytest.fixture
def office_clients(db):
    visible = Client.objects.create(name="Example Stationery Office", country="CA")
    hidden = Client.objects.create(name="Example Desktop Office", country="US")
    return visible, hidden


def _edit_data(catalog, **changes):
    return {
        "name": catalog.name,
        "description": catalog.description,
        "is_active": "on",
        "expected_revision": catalog.revision,
        "reason": "Review who can order",
        **changes,
    }


def _edit(actor, catalog, **changes):
    return services.update_catalog(
        actor=actor,
        catalog_id=catalog.pk,
        expected_revision=catalog.revision,
        reason="Review who can order",
        **changes,
    )


def test_admin_sets_and_clears_the_audience(client, admin, office_clients):
    office, other = office_clients
    client.force_login(admin)
    create_url = reverse("request_forms:catalog-create")
    create = client.get(create_url)
    assert 'name="clients"' in create.content.decode()
    assert "Named organizations" in create.content.decode()

    response = client.post(create_url, {"name": "Desk supplies", "clients": [office.pk]})
    assert response.status_code == 302, response.context["form"].errors
    catalog = Catalog.objects.get(key="desk-supplies")
    event = AuditEvent.objects.get(action="catalog.created", object_id=str(catalog.pk))
    assert event.actor == admin
    assert event.after["clients"] == [office.pk]

    detail_url = reverse("request_forms:catalog-detail", args=[catalog.pk])
    detail = client.get(detail_url).content.decode()
    assert office.name in detail
    assert other.name not in detail
    assert not EVERY_ORGANIZATION_FACT.search(detail)

    edit_url = reverse("request_forms:catalog-edit", args=[catalog.pk])
    form = client.get(edit_url).context["form"]
    assert form["clients"].value() == [office.pk]
    assert client.post(edit_url, _edit_data(catalog)).status_code == 302
    catalog.refresh_from_db()
    assert not catalog.clients.exists()
    assert EVERY_ORGANIZATION_FACT.search(client.get(detail_url).content.decode())
    event = AuditEvent.objects.get(action="catalog.updated", object_id=str(catalog.pk))
    assert event.reason == "Review who can order"
    assert event.before["clients"] == [office.pk]
    assert event.after["clients"] == []
    assert event.after["revision"] == catalog.revision


def test_membership_changes_need_role_reason_and_current_revision(
    admin, agent, catalog, office_clients
):
    office, other = office_clients
    with pytest.raises(PermissionDenied):
        _edit(agent, catalog, clients=[office])
    with pytest.raises(ValidationError, match="reason"):
        services.update_catalog(
            actor=admin,
            catalog_id=catalog.pk,
            expected_revision=catalog.revision,
            reason="",
            clients=[office],
        )
    updated = _edit(admin, catalog, clients=[office, office])
    assert updated.revision == catalog.revision + 1
    with pytest.raises(ValidationError, match="Reload"):
        _edit(admin, catalog, clients=[other])
    with pytest.raises(ValidationError, match="Nothing changed"):
        _edit(admin, updated, clients=[office])
    assert list(updated.clients.all()) == [office]
    assert AuditEvent.objects.filter(action="catalog.updated").count() == 1


def test_inactive_organizations_can_be_retained_or_removed_but_not_added(
    client, admin, catalog, office_clients
):
    old, never_assigned = office_clients
    catalog = _edit(admin, catalog, clients=[old])
    Client.objects.filter(pk__in=[old.pk, never_assigned.pk]).update(is_active=False)

    client.force_login(admin)
    url = reverse("request_forms:catalog-edit", args=[catalog.pk])
    edit = client.get(url)
    assert old.name in edit.content.decode()
    refused = client.post(url, _edit_data(catalog, clients=[old.pk, never_assigned.pk]))
    assert refused.context["form"].has_error("clients")
    assert never_assigned.name not in refused.content.decode()
    with pytest.raises(ValidationError) as invalid:
        _edit(admin, catalog, clients=[never_assigned])
    assert list(invalid.value.error_dict) == ["clients"]
    edited = _edit(admin, catalog, clients=[old], description="Recycled office paper")
    assert list(edited.clients.all()) == [old]
    cleared = _edit(admin, edited, clients=[])
    assert not cleared.clients.exists()


def test_scoped_admin_preserves_list_and_cannot_see_hidden_clients_in_setup(
    client, admin, catalog, office_clients
):
    office, other = office_clients
    initial = services.update_catalog(
        actor=admin,
        catalog_id=catalog.pk,
        expected_revision=catalog.revision,
        reason=f"Add {other.name}",
        clients=[office, other],
    )
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country="CA")
    RegionGrant.objects.create(user=admin, region=region, granted_by=admin)
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(admin)

    edit_url = reverse("request_forms:catalog-edit", args=[catalog.pk])
    detail_url = reverse("request_forms:catalog-detail", args=[catalog.pk])
    edit = client.get(edit_url)
    detail = client.get(detail_url)
    for body in (edit.content.decode(), detail.content.decode()):
        assert office.name in body
        assert other.name not in body
        assert "outside your access" in body
    assert edit.context["form"].fields["clients"].disabled
    assert edit.context["form"]["keep_clients"].value()
    assert not EVERY_ORGANIZATION_FACT.search(detail.content.decode())

    refused = client.post(edit_url, _edit_data(initial, clients=[office.pk], name="Office paper"))
    assert refused.context["form"].has_error("clients")
    assert other.name not in refused.content.decode()
    with pytest.raises(ValidationError, match="clients"):
        _edit(admin, initial, clients=[])
    with pytest.raises(ValidationError, match="clients"):
        services.create_catalog(actor=admin, key="labels", name="Labels", clients=[other])
    created = services.create_catalog(actor=admin, key="folders", name="Folders", clients=[office])
    assert list(created.clients.all()) == [office]

    assert client.post(edit_url, _edit_data(initial, name="Office paper")).status_code == 302
    catalog.refresh_from_db()
    assert catalog.name == "Office paper"
    assert set(catalog.clients.all()) == set(office_clients)

    # A form drawn with the list disabled kept no selected values in the submission.
    # Gaining access before saving that form still must not be interpreted as clearing the list.
    RegionGrant.objects.create(user=admin, region=None, granted_by=admin)
    response = client.post(
        edit_url,
        _edit_data(catalog, name="Office paper and envelopes", keep_clients="True"),
    )
    assert response.status_code == 302, response.context["form"].errors
    assert set(catalog.clients.all()) == set(office_clients)
    assert other.name in client.get(detail_url).content.decode()


@pytest.mark.parametrize("invalid", ["", "12", {}, [None], [2**63], [0]])
def test_invalid_direct_selection_does_not_open_a_named_offer(
    admin, catalog, office_clients, invalid
):
    office, other = office_clients
    catalog = _edit(admin, catalog, clients=[office, other])
    with pytest.raises(ValidationError, match="clients"):
        _edit(admin, catalog, clients=invalid)
    assert set(catalog.clients.all()) == set(office_clients)


def test_reverse_migration_refuses_to_drop_audiences(catalog, office_clients):
    guard = import_module("request_forms.migrations.0008_catalog_clients").REVERSE
    with connection.cursor() as cursor:
        cursor.execute(guard)
        catalog.clients.add(office_clients[0])
        with pytest.raises(DatabaseError, match="0008 cannot be reversed"), transaction.atomic():
            cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_audience_change_locks_catalog_and_client_until_commit(admin, catalog, office_clients):
    office, _ = office_clients

    def try_change(row):
        return other_connection(
            lambda: type(row).objects.select_for_update(no_key=True, nowait=True).get(pk=row.pk)
        )

    with transaction.atomic():
        _edit(admin, catalog, clients=[office])
        for row in (catalog, office):
            with pytest.raises(DatabaseError) as blocked:
                try_change(row)
            assert blocked.value.__cause__.sqlstate == "55P03"

    assert try_change(catalog) == catalog
    assert try_change(office) == office
