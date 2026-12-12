"""The inbound orders contract uses live scope and captured ticket data together."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite
from desk.models import RequestEntry, ServiceRequest
from inbound import services
from inbound.models import Activity, Receipt, Scope
from links.models import ExternalRecordLink, ExternalSystem, LinkAttachment
from request_forms.models import (
    Audience,
    Catalog,
    FieldKind,
    FieldValue,
    FilledForm,
    RequestTemplate,
)
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db


@pytest.fixture
def logistics():
    admin = User.objects.create_user("orders_admin", "orders-admin@example.invalid")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    system = ExternalSystem.objects.create(key="env-import", name="Example Environmental LIMS")
    connection = services.connect(actor=admin, system_id=system.pk)
    token, secret = services.issue_token(
        actor=admin,
        connection_id=connection.pk,
        scopes=[Scope.ORDERS],
        expires_at=timezone.now() + timedelta(days=5),
    )
    account = Client.objects.create(name="Example Water Authority", account_number="WA-42")
    site = ClientSite.objects.create(
        client=account, code="INLET", name="Inlet facility", instructions="DOOR-SENTINEL"
    )
    group = RequestCategory.objects.create(key="logistics", name="Logistics")
    supplies = RequestCategory.objects.create(key="supply-order", name="Supplies", parent=group)
    pickup = RequestCategory.objects.create(key="pickup", name="Pickup", parent=group)
    general = RequestCategory.objects.create(key="general", name="General", parent=group)
    team = Team.objects.create(slug="orders-team", name="Orders")
    return SimpleNamespace(
        admin=admin,
        system=system,
        connection=connection,
        token=token,
        auth={"secure": True, "headers": {"Authorization": f"Bearer {secret}"}},
        account=account,
        site=site,
        supplies=supplies,
        pickup=pickup,
        general=general,
        team=team,
    )


def _grant(setup, *, fields=(), clients=(), sites=()):
    setup.connection = services.set_policy(
        actor=setup.admin,
        connection_id=setup.connection.pk,
        expected_revision=setup.connection.revision,
        reason="Configure synthetic logistics integration",
        clients=[setup.account, *clients],
        sites=[setup.site, *sites],
        categories=[setup.supplies, setup.pickup, setup.general],
        order_categories=[setup.supplies, setup.pickup],
        order_fields=fields,
    )


def _ticket(setup, **overrides):
    data = {
        "client": setup.account,
        "site": setup.site,
        "category": setup.supplies,
        "created_by": setup.admin,
        "team": setup.team,
        "channel": "phone",
        "subject": "SUBJECT-SENTINEL",
        "reported_by": "CALLER-SENTINEL",
        "resolution_summary": "RESOLUTION-SENTINEL",
    }
    ticket = ServiceRequest.objects.create(**(data | overrides))
    ticket.number = f"REQ-{ticket.pk:06d}"
    ticket.save(update_fields=["number"])
    return ticket


def _filled(ticket, template):
    return FilledForm.objects.create(
        request=ticket,
        template=template,
        template_key=template.key,
        template_name=template.name,
        created_by=ticket.created_by,
    )


def _value(filled, field, value, **overrides):
    details = {
        "key": field.key,
        "label": field.label,
        "kind": field.kind,
        "audience": field.audience,
        "holds_patient_information": field.holds_patient_information,
        "position": field.position,
    }
    return FieldValue.objects.create(
        filled_form=filled,
        field=field,
        value=value,
        entered_by=filled.created_by,
        **(details | overrides),
    )


def _detail(client, setup, ticket, code=None):
    return client.get(
        reverse("inbound:order-detail", args=[ticket.number]),
        {"account_code": setup.account.account_number if code is None else code},
        **setup.auth,
    )


def _changed(client, setup, **query):
    return client.get(
        reverse("inbound:order-list"),
        {"account_code": setup.account.account_number, "changed_since": "2000-01-01T00:00:00Z"}
        | query,
        **setup.auth,
    )


def _reference(client, setup, **data):
    return client.post(
        reverse("inbound:order-reference"),
        {"account_code": setup.account.account_number, "record_type": "custody_form"} | data,
        content_type="application/json",
        **setup.auth,
    )


def test_project_items_from_capture_and_preserve_exact_pickup_values(client, logistics):
    supplies = RequestTemplate.objects.create(
        key="supply-order", name="Supply order", category=logistics.supplies
    )
    pickup = RequestTemplate.objects.create(key="pickup", name="Pickup", category=logistics.pickup)
    catalog = Catalog.objects.create(key="kits", name="Bottle kits")
    kit = catalog.items.create(code="ORIGINAL-CODE", name="Catalog display name", unit="Box")
    legacy = catalog.items.create(name="Legacy catalog display name")
    items = supplies.fields.create(
        key="items", label="Items", kind=FieldKind.ITEMS, catalog=catalog
    )
    tracking = supplies.fields.create(
        key="tracking", label="Tracking number", kind=FieldKind.SHORT_TEXT, audience=Audience.SHOWN
    )
    ready = pickup.fields.create(key="ready-at", label="Ready", kind=FieldKind.DATETIME)
    count = pickup.fields.create(key="container-count", label="Containers", kind=FieldKind.NUMBER)
    courier = pickup.fields.create(
        key="courier", label="Courier", kind=FieldKind.SHORT_TEXT, audience=Audience.STAFF
    )
    _grant(logistics, fields=[items, tracking, ready, count, courier])

    order = _ticket(logistics)
    pickup_ticket = _ticket(logistics, category=logistics.pickup)
    order_form, pickup_form = _filled(order, supplies), _filled(pickup_ticket, pickup)
    _value(
        order_form,
        items,
        [
            {
                "item": kit.pk,
                "code": kit.code,
                "quantity": 2,
                "name": "BOTTLE-NAME-SENTINEL",
                "unit": "BOTTLE-UNIT-SENTINEL",
                "extra": "CAPTURE-EXTRA-SENTINEL",
            },
            {"item": legacy.pk, "code": "", "quantity": 7},
            {"item": 9223372036854775807, "quantity": 1},
            {"item": kit.pk, "code": kit.code, "quantity": True},
        ],
    )
    old = _value(order_form, tracking, "OLD-SENTINEL", superseded_at=timezone.now())
    _value(order_form, tracking, "SHIP-123", replaces=old, reason="Synthetic correction")
    _value(pickup_form, ready, "2026-11-01 01:30")
    _value(pickup_form, count, "1234567890.1234")
    _value(pickup_form, courier, "ROUTE-7")
    type(kit).objects.filter(pk=kit.pk).update(code="CHANGED-CODE", is_active=False)
    RequestEntry.objects.create(
        request=order, author=logistics.admin, kind="note", body="CONVERSATION-SENTINEL"
    )

    response = _detail(client, logistics, order)
    assert response.status_code == 200
    assert response.json() == {
        "number": order.number,
        "status": "open",
        "account_code": logistics.account.account_number,
        "site": {"code": "INLET", "name": "Inlet facility"},
        "updated_at": order.updated_at.isoformat().replace("+00:00", "Z"),
        "items": [
            {"catalog_key": "kits", "code": "ORIGINAL-CODE", "quantity": 2},
            {"catalog_key": "kits", "code": None, "quantity": 7},
            {"catalog_key": None, "code": None, "quantity": 1},
        ],
        "fields": {"tracking": "SHIP-123"},
    }
    assert b"SENTINEL" not in response.content
    assert _detail(client, logistics, pickup_ticket).json()["fields"] == {
        "ready-at": "2026-11-01 01:30",
        "container-count": "1234567890.1234",
        "courier": "ROUTE-7",
    }
    activity = Activity.objects.get(token=logistics.token, ticket_ids=[order.pk])
    assert activity.scope == Scope.ORDERS
    assert activity.outcome == Activity.Outcome.READ
    assert not Receipt.objects.filter(connection=logistics.connection).exists()


def test_omit_current_or_captured_patient_staff_only_and_ungranted_answers(client, logistics):
    pickup = RequestTemplate.objects.create(key="pickup", name="Pickup", category=logistics.pickup)
    fields = {
        key: pickup.fields.create(key=key, label=key.title(), kind=FieldKind.SHORT_TEXT)
        for key in (
            "captured-private",
            "reclassified",
            "former-staff",
            "now-staff",
            "allowed-text",
            "retired",
            "never-allowed",
            "site-contact",
        )
    }
    _grant(
        logistics,
        fields=[
            field for key, field in fields.items() if key not in {"never-allowed", "site-contact"}
        ],
    )
    # A stale or manually retained grant for the known contact field does not authorize it.
    logistics.connection.order_fields.add(fields["site-contact"])

    ticket = _ticket(logistics, category=logistics.pickup)
    filled = _filled(ticket, pickup)
    for key, field in fields.items():
        _value(
            filled,
            field,
            "PUBLIC-ROUTE" if key == "allowed-text" else f"{key}-SENTINEL",
            audience=Audience.STAFF if key == "former-staff" else Audience.CLIENT,
            holds_patient_information=key == "captured-private",
        )
    field_model = type(fields["reclassified"])
    field_model.objects.filter(pk=fields["reclassified"].pk).update(holds_patient_information=True)
    field_model.objects.filter(pk=fields["now-staff"].pk).update(audience=Audience.STAFF)
    field_model.objects.filter(pk=fields["retired"].pk).update(is_active=False)

    response = _detail(client, logistics, ticket)
    assert response.status_code == 200
    assert response.json()["fields"] == {"allowed-text": "PUBLIC-ROUTE"}
    assert b"SENTINEL" not in response.content

    other_form = RequestTemplate.objects.create(
        key="other-pickup", name="Other pickup form", category=logistics.pickup
    )
    similar = other_form.fields.create(
        key="allowed-text", label="Allowed-Text", kind=FieldKind.SHORT_TEXT
    )
    other_ticket = _ticket(logistics, category=logistics.pickup)
    _value(_filled(other_ticket, other_form), similar, "DIFFERENT-FIELD-SENTINEL")
    assert _detail(client, logistics, other_ticket).json()["fields"] == {}


def test_require_exact_granted_account_active_site_and_unrestricted_order_category(
    client, logistics
):
    _grant(logistics)
    allowed = _ticket(logistics)
    other_account = Client.objects.create(name="Other water authority", account_number="OTHER")
    other_site = ClientSite.objects.create(client=logistics.account, code="DEPOT", name="Depot")
    missing_site = _ticket(logistics, site=None)
    out_of_scope_site = _ticket(logistics, site=other_site)
    general_ticket = _ticket(logistics, category=logistics.general)
    for code in ("wa-42", "WA-42 ", "OTHER", "UNKNOWN"):
        assert _detail(client, logistics, allowed, code).json() == {"error": "not_found"}
    assert _changed(client, logistics, account_code=other_account.account_number).status_code == 404
    for ticket in (missing_site, out_of_scope_site, general_ticket):
        assert _detail(client, logistics, ticket).status_code == 404
    assert [row["number"] for row in _changed(client, logistics).json()["orders"]] == [
        allowed.number
    ]

    RequestCategory.objects.filter(pk=logistics.supplies.pk).update(is_restricted=True)
    assert _detail(client, logistics, allowed).status_code == 404
    assert _changed(client, logistics).json() == {"orders": [], "next_cursor": None}
    RequestCategory.objects.filter(pk=logistics.supplies.pk).update(is_restricted=False)

    ClientSite.objects.filter(pk=logistics.site.pk).update(is_active=False)
    assert _detail(client, logistics, allowed).status_code == 404


def test_keyset_pages_ties_and_binds_cursor_to_exact_account_and_window(client, logistics):
    other_account = Client.objects.create(name="Example County", account_number="COUNTY")
    _grant(logistics, clients=[other_account])
    tickets = [_ticket(logistics) for _ in range(4)]
    at = datetime(2026, 12, 1, 0, 0, 0, 123456, tzinfo=UTC)
    ServiceRequest.objects.filter(pk=tickets[0].pk).update(
        updated_at=at - timedelta(microseconds=1)
    )
    ServiceRequest.objects.filter(pk__in=[ticket.pk for ticket in tickets[1:]]).update(
        updated_at=at
    )

    since = "2026-12-01T00:00:00.123456Z"
    first = _changed(client, logistics, changed_since=since, limit="2").json()
    assert [row["number"] for row in first["orders"]] == [ticket.number for ticket in tickets[1:3]]
    cursor = first["next_cursor"]
    assert cursor
    second = _changed(
        client,
        logistics,
        changed_since="2026-11-30T19:00:00.123456-05:00",
        limit="2",
        cursor=cursor,
    ).json()
    assert [row["number"] for row in second["orders"]] == [tickets[-1].number]
    assert second["next_cursor"] is None

    for response in (
        _changed(client, logistics, changed_since=since, cursor=cursor + "X"),
        _changed(client, logistics, changed_since=since, cursor=cursor, account_code="COUNTY"),
        _changed(client, logistics, cursor=cursor),
    ):
        assert response.status_code == 400
        assert response.json() == {"error": "invalid_cursor"}
    assert _changed(client, logistics, changed_since="2026-12-01T00:00:00").status_code == 400
    assert (
        _changed(client, logistics, changed_since="2026-12-01T00:00:00.1234567Z").status_code == 400
    )
    assert _changed(client, logistics, limit="51").status_code == 400


def _attach(setup, ticket, *, record=None, system=None, **details):
    if record is None:
        record = ExternalRecordLink.objects.create(
            system=system or setup.system,
            created_by=setup.admin,
            **{
                "record_type": "custody_form",
                "identifier_scheme": "chain",
                "identifier": "CHAIN-42",
                "display_label": "Custody form",
            }
            | details,
        )
    return LinkAttachment.objects.create(
        request=ticket, link=record, added_by=setup.admin, is_person=record.is_person
    )


def test_reference_only_current_owned_exact_and_unique_in_order_scope(client, logistics):
    _grant(logistics)
    allowed = _ticket(logistics)
    other_order = _ticket(logistics, category=logistics.pickup)
    other_category = _ticket(logistics, category=logistics.general)
    another_system = ExternalSystem.objects.create(key="another", name="Another system")
    _attach(logistics, other_order, system=another_system)
    _attach(logistics, other_category)
    lookup = {"identifier": "CHAIN-42", "identifier_scheme": "chain"}
    assert _reference(client, logistics, **lookup).status_code == 404
    owned = ExternalRecordLink.objects.get(system=logistics.system)
    match = _attach(logistics, allowed, record=owned)
    assert _reference(client, logistics, **lookup).json()["number"] == allowed.number
    assert _reference(client, logistics, identifier=lookup["identifier"]).status_code == 404
    assert _reference(client, logistics, **(lookup | {"identifier": "chain-42"})).status_code == 404

    _attach(logistics, other_order, record=owned)
    conflict = _reference(client, logistics, **lookup)
    assert conflict.status_code == 409
    assert conflict.json() == {"error": "ambiguous_reference"}

    LinkAttachment.objects.filter(pk=match.pk).update(
        removed_at=timezone.now(), removed_by=logistics.admin, removal_reason="Synthetic removal"
    )
    assert _reference(client, logistics, **lookup).json()["number"] == other_order.number
    _attach(logistics, allowed, record_type="patient", identifier="PERSON-SENTINEL", is_person=True)
    person = _reference(client, logistics, record_type="patient", identifier="PERSON-SENTINEL")
    assert person.status_code == 400
    assert b"PERSON-SENTINEL" not in person.content


def test_links_scope_alone_cannot_read_an_order(client, logistics):
    _grant(logistics)
    ticket = _ticket(logistics)
    _, secret = services.issue_token(
        actor=logistics.admin,
        connection_id=logistics.connection.pk,
        scopes=[Scope.LINKS],
        expires_at=timezone.now() + timedelta(days=5),
    )
    logistics.auth["headers"]["Authorization"] = f"Bearer {secret}"
    assert _detail(client, logistics, ticket).status_code == 403
