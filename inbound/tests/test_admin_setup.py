"""The server authorizes browser setup, and credentials exist only in issuance responses."""

import re
from datetime import timedelta
from uuid import uuid4

import pytest
from django.contrib.auth.models import Group
from django.test import Client as Browser
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite
from core.models import AuditEvent
from inbound import services
from inbound.models import Connection, Scope, Token
from links.models import ExternalSystem, SystemKind
from locations.models import Region
from region_access.models import RegionGrant, RegionPolicy
from request_forms.models import Audience, FieldKind, RequestTemplate, TemplateField
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db


def user(name, role):
    account = User.objects.create_user(name, f"{name}@example.invalid")
    account.groups.add(Group.objects.get_or_create(name=role)[0])
    return account


def url(name, *args):
    return reverse(f"inbound_admin:{name}", args=args)


@pytest.fixture
def administrator():
    return user("inbound-admin", "admin")


@pytest.fixture
def system():
    return ExternalSystem.objects.create(
        name="Example source", key="example-source", kind=SystemKind.OPENBGA
    )


@pytest.fixture
def access_records():
    org = Client.objects.create(name="Example clinic", account_number="EX-31")
    site = ClientSite.objects.create(client=org, name="Main", code="EX-MAIN")
    group = RequestCategory.objects.create(key="example-logistics", name="Example logistics")
    category = RequestCategory.objects.create(
        key="example-pickup", name="Example pickup", parent=group
    )
    template = RequestTemplate.objects.create(
        key="example-pickup", name="Example pickup", category=category
    )
    field = TemplateField.objects.create(
        template=template, key="ready-time", label="Ready time", kind=FieldKind.DATETIME
    )
    return org, site, category, field


def policy_data(connection, *, org, site, category, field, **changes):
    return {
        "expected_revision": connection.revision,
        "clients": [org.pk],
        "sites": [site.pk],
        "categories": [category.pk],
        "order_categories": [category.pk],
        "order_fields": [field.pk],
        "allow_person_links": "on",
        "snapshot_days": 7,
        "snapshot_keys": "order_state\nplaced_at",
        "reason": "Set up inventory integration.",
        **changes,
    }


def test_connect_and_save_policy_with_audit(client, administrator, system, access_records):
    org, site, category, field = access_records
    unusable = ExternalSystem.objects.create(
        name="Example billing", key="example-billing", kind=SystemKind.BILLING
    )
    client.force_login(administrator)
    overview = client.get(url("index"))
    assert system.name in overview.text and unusable.name not in overview.text
    assert client.get(url("connect", system.pk)).status_code == 200
    assert not Connection.objects.exists()
    invalid = client.post(url("connect", unusable.pk))
    assert invalid.status_code == 200 and "Action unavailable" in invalid.text
    assert not Connection.objects.exists()

    response = client.post(url("connect", system.pk))
    assert response.status_code == 302
    assert response.url == url("detail", system.pk)
    connection = Connection.objects.get(system=system)
    assert not connection.clients.exists() and not connection.tokens.exists()
    assert not connection.account.is_active and not connection.account.has_usable_password()
    assert client.post(url("connect", system.pk)).status_code == 302
    assert Connection.objects.count() == 1

    data = policy_data(connection, org=org, site=site, category=category, field=field)
    response = client.post(url("policy", system.pk), data)
    assert response.status_code == 302
    connection.refresh_from_db()
    assert list(connection.clients.all()) == [org]
    assert list(connection.sites.all()) == [site]
    assert list(connection.categories.all()) == [category]
    assert list(connection.order_categories.all()) == [category]
    assert list(connection.order_fields.all()) == [field]
    assert connection.allow_person_links and connection.snapshot_keys == [
        "order_state",
        "placed_at",
    ]
    event = AuditEvent.objects.get(action="inbound.policy", object_id=str(connection.pk))
    assert event.actor == administrator and event.reason == data["reason"]
    detail = client.get(response.url)
    assert detail.status_code == 200
    assert "Saved access policy" in detail.text and data["reason"] in detail.text
    assert org.name in detail.text and field.label in detail.text

    stale = client.post(url("policy", system.pk), {**data, "snapshot_days": 10})
    assert stale.status_code == 200 and "This connection changed" in stale.text
    connection.refresh_from_db()
    assert connection.snapshot_days == 7


def test_policy_validates_selected_combinations_and_bounds(
    client, administrator, system, access_records
):
    org, site, category, field = access_records
    other = Client.objects.create(name="Other Clinic")
    other_site = ClientSite.objects.create(client=other, name="West")
    restricted = RequestCategory.objects.create(
        key="restricted", parent=category.parent, name="Restricted", is_restricted=True
    )
    staff_only = TemplateField.objects.create(
        template=field.template,
        key="internal",
        label="Internal",
        kind=FieldKind.SHORT_TEXT,
        audience=Audience.STAFF,
    )
    connection = services.connect(actor=administrator, system_id=system.pk)
    client.force_login(administrator)
    args = dict(org=org, site=site, category=category, field=field)
    for invalid, expected_field in (
        ({"sites": [other_site.pk]}, "sites"),
        ({"categories": [restricted.pk]}, "categories"),
        ({"categories": []}, "order_categories"),
        ({"order_categories": []}, "order_fields"),
        ({"order_fields": [staff_only.pk]}, "order_fields"),
        ({"snapshot_keys": "duplicate\nduplicate"}, "snapshot_keys"),
        ({"snapshot_keys": "\n".join(f"key-{i}" for i in range(21))}, "snapshot_keys"),
        ({"snapshot_keys": "invalid key"}, "snapshot_keys"),
        ({"snapshot_days": 31}, "snapshot_days"),
        ({"reason": " "}, "reason"),
    ):
        response = client.post(url("policy", system.pk), policy_data(connection, **args, **invalid))
        assert expected_field in response.context["form"].errors
        assert not AuditEvent.objects.filter(action="inbound.policy").exists()
    response = client.post(
        url("policy", system.pk),
        policy_data(connection, **args, snapshot_keys="\r\n".join(f"k{i:039}" for i in range(20))),
    )
    assert response.status_code == 302


def test_browser_routes_and_lookups_require_lab_wide_administrator(
    client, administrator, system, access_records
):
    connected = services.connect(actor=administrator, system_id=system.pk)
    staff = user("inbound-staff", "supervisor")
    RegionPolicy.objects.create(is_enabled=True)
    region = Region.objects.create(name="Example coast")
    RegionGrant.objects.create(user=administrator, region=region, granted_by=administrator)
    actions = (
        url("index"),
        url("connect", system.pk),
        url("detail", system.pk),
        url("policy", system.pk),
        url("issue", system.pk),
        url("revoke", system.pk, uuid4()),
    )
    lookups = [
        reverse("lookup", args=[f"inbound-{kind}"])
        for kind in ("clients", "sites", "categories", "order-fields")
    ]
    for account in (staff, administrator):
        client.force_login(account)
        for destination in (*actions, *lookups):
            assert client.get(destination, secure=True).status_code == 403
        for destination in (actions[1], *actions[3:]):
            assert client.post(destination, secure=True).status_code == 403
    connected.refresh_from_db()
    assert connected.revision == 1 and not Token.objects.exists()
    RegionGrant.objects.create(user=administrator, region=None, granted_by=administrator)
    client.force_login(administrator)
    assert client.get(url("detail", system.pk), secure=True).status_code == 200
    for destination in lookups:
        payload = client.get(destination, data={"q": "Example"}, secure=True).json()
        assert len(payload["results"]) == 1
        assert "Example" in payload["results"][0]["text"]


def test_issue_only_discloses_secret_on_csrf_protected_https_post_and_keeps_two_slots(
    administrator, system
):
    connection = services.connect(actor=administrator, system_id=system.pk)
    browser = Browser(enforce_csrf_checks=True)
    browser.force_login(administrator)
    target = url("issue", system.pk)
    data = {
        "scopes": [Scope.NC_OPEN, Scope.LINKS],
        "expires_at": (timezone.now() + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M"),
    }
    https = {"secure": True, "HTTP_ORIGIN": "https://testserver"}
    assert browser.get(target, secure=True).status_code == 200
    assert browser.post(target, data, **https).status_code == 403
    data["csrfmiddlewaretoken"] = browser.cookies["csrftoken"].value
    assert browser.post(target, data).status_code == 403
    assert not connection.tokens.exists()

    first = browser.post(target, data, **https)
    assert first.status_code == 200 and "Token issued" in first.text
    assert "no-store" in first["Cache-Control"] and "private" in first["Cache-Control"]
    assert first["Referrer-Policy"] == "no-referrer"
    token = connection.tokens.get()
    match = re.search(rf"{token.pk}\.([A-Za-z0-9_-]{{43}})", first.text)
    assert match is not None
    secret = match.group(1)
    matches_digest = token.digest == services.digest(secret)
    assert matches_digest
    assert token.scopes == [Scope.LINKS, Scope.NC_OPEN]
    for destination in (target, url("detail", system.pk), url("index")):
        leaked = secret in browser.get(destination, secure=True).text
        assert not leaked
    leaked = secret in str(list(AuditEvent.objects.values())) or secret in str(
        dict(browser.session)
    )
    assert not leaked

    assert browser.post(target, data, **https).status_code == 200
    blocked = browser.post(target, data, **https)
    assert "Revoke one of the two live tokens" in blocked.text
    assert connection.tokens.count() == 2


def test_revoke_uses_the_connection_and_requires_a_reason(client, administrator, system):
    connection = services.connect(actor=administrator, system_id=system.pk)
    token, _ = services.issue_token(
        actor=administrator,
        connection_id=connection.pk,
        scopes=[Scope.ORDERS],
        expires_at=timezone.now() + timedelta(days=7),
    )
    other = ExternalSystem.objects.create(name="Second source", key="second-source")
    services.connect(actor=administrator, system_id=other.pk)
    client.force_login(administrator)
    assert client.post(url("revoke", other.pk, token.pk), {"reason": "Rotate."}).status_code == 404
    target = url("revoke", system.pk, token.pk)
    assert client.get(target).status_code == 200
    invalid = client.post(target, {"reason": " "})
    assert "reason" in invalid.context["form"].errors
    assert client.post(target, {"reason": "Rotate."}).status_code == 302
    token.refresh_from_db()
    assert token.revoked_by == administrator and token.reason == "Rotate."
    assert not token.is_live
    assert client.post(target, {"reason": "Again."}).status_code == 200
    assert AuditEvent.objects.filter(action="inbound.revoked", object_id=str(token.pk)).count() == 1
