"""Shared contract for machine calls and administration. All systems here are synthetic."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import AuditEvent, LabModule
from inbound import auth, services
from inbound.models import Activity, Receipt, Scope, Token, Window
from inbound.transport import BODY_LIMIT, Result, endpoint
from links.models import ExternalSystem, SystemKind
from links.services import update_system
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin():
    user = User.objects.create_user("apiadmin", "apiadmin@example.invalid")
    user.groups.add(Group.objects.get_or_create(name="admin")[0])
    return user


@pytest.fixture
def system():
    return ExternalSystem.objects.create(key="source", name="Example", kind=SystemKind.OPENBGA)


@pytest.fixture
def connection(admin, system):
    return services.connect(actor=admin, system_id=system.pk)


def issue(admin, connection, *scopes, days=3):
    return services.issue_token(
        actor=admin,
        connection_id=connection.pk,
        scopes=list(scopes),
        expires_at=timezone.now() + timedelta(days=days),
    )


def get(credential, client=None, **kwargs):
    return (client or Client()).get(
        reverse("inbound:capabilities"),
        secure=True,
        HTTP_AUTHORIZATION=f"Bearer {credential}",
        **kwargs,
    )


def test_connect_and_rotation(admin, connection):
    actor = connection.account
    assert services.machine_account(actor)
    assert not actor.has_usable_password()
    assert not connection.clients.exists() and not connection.categories.exists()
    assert not connection.sites.exists() and not connection.order_fields.exists()
    with pytest.raises(ValidationError):
        services.connect(actor=admin, system_id=connection.system_id)

    first, first_key = issue(admin, connection, Scope.ORDERS, days=366)
    second, second_key = issue(admin, connection, Scope.LINKS)
    assert first.digest != first_key.split(".")[1]
    assert str(first.pk) == first_key.split(".")[0]
    audit = str(list(AuditEvent.objects.values("after", "before", "reason")))
    assert first_key.split(".")[1] not in audit and first.digest not in audit
    with pytest.raises(ValidationError, match="two live"):
        issue(admin, connection, Scope.LINKS)
    with pytest.raises(ValidationError):
        services.revoke_token(actor=admin, token_id=first.pk, reason="  ")
    revoked = services.revoke_token(actor=admin, token_id=first.pk, reason="Replaced")
    assert not revoked.is_live and revoked.revoked_by == admin and revoked.reason == "Replaced"
    with pytest.raises(ValidationError):
        services.revoke_token(actor=admin, token_id=first.pk, reason="Again")
    with pytest.raises(DatabaseError), transaction.atomic():
        Token.objects.filter(pk=first.pk).update(reason="Changed")
    assert get(first_key).status_code == 401
    assert get(second_key).json()["scopes"] == [Scope.LINKS]
    assert second.is_live and issue(admin, connection, Scope.ORDERS)[0].is_live


def test_expiry_frees_one_slot_and_capabilities_rechecks_live_state(admin, connection, monkeypatch):
    first, key = issue(admin, connection, Scope.NC_READ, days=1)
    second, _ = issue(admin, connection, Scope.ORDERS, days=3)
    assert get(key).status_code == 200
    monkeypatch.setattr(timezone, "now", lambda: first.expires_at)
    assert not first.is_live and second.is_live
    assert get(key).status_code == 401
    assert issue(admin, connection, Scope.NC_OPEN)[0].is_live
    assert Activity.objects.count() == 1


def test_eligibility_and_limits(admin, system):
    for field, value in [("kind", SystemKind.LIS), ("is_active", False)]:
        ExternalSystem.objects.filter(pk=system.pk).update(**{field: value})
        with pytest.raises(ValidationError):
            services.connect(actor=admin, system_id=system.pk)
        system.save()
    connection = services.connect(actor=admin, system_id=system.pk)
    for scopes, days in [([], 1), (["other"], 1), ([Scope.LINKS], 0), ([Scope.LINKS], 367)]:
        with pytest.raises(ValidationError):
            issue(admin, connection, *scopes, days=days)
    _, credential = issue(admin, connection, Scope.LINKS)
    update_system(
        actor=admin,
        system_id=system.pk,
        expected_revision=1,
        reason="Suspend the integration",
        is_active=False,
    )
    assert get(credential).status_code == 401
    with pytest.raises(ValidationError):
        issue(admin, connection, Scope.LINKS)


def test_regional_admin_cannot_change_lab_wide_grants(admin, connection):
    RegionPolicy.objects.create(is_enabled=True)
    assert not services.can_manage(admin)
    with pytest.raises(PermissionDenied):
        issue(admin, connection, Scope.LINKS)
    with pytest.raises(PermissionDenied):
        services.set_policy(
            actor=admin,
            connection_id=connection.pk,
            expected_revision=1,
            reason="Review",
            allow_person_links=True,
        )
    RegionGrant.objects.create(user=admin, region=None, granted_by=admin)
    assert services.can_manage(admin)
    issue(admin, connection, Scope.LINKS)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        issue(admin, connection, Scope.LINKS)


def test_capabilities_ignore_browser_and_record_only_metadata(admin, connection, client):
    client.force_login(admin)
    path = reverse("inbound:capabilities")
    assert client.get(path, secure=True).status_code == 401
    token, key = issue(admin, connection, Scope.NC_READ, Scope.LINKS)
    assert client.get(path, HTTP_AUTHORIZATION=f"Bearer {key}").status_code == 400
    assert not Activity.objects.exists()
    response = get(key, client=client)
    assert response.status_code == 200
    assert response.json() == {
        "scopes": sorted([Scope.NC_READ, Scope.LINKS]),
        "expires_at": token.expires_at.isoformat(),
        "modules": {"nonconformance": False},
    }
    assert "no-store" in response["Cache-Control"]
    record = Activity.objects.get()
    assert record.token == token and record.scope == ""
    assert record.operation == "capabilities" and record.outcome == "read"
    assert record.request_ref == response["X-Request-ID"]
    assert not record.ticket_ids and not record.nc_ids
    with pytest.raises(DatabaseError), transaction.atomic():
        record.delete()
    LabModule.objects.update_or_create(key="nonconformance", defaults={"is_enabled": True})
    assert get(key).json()["modules"] == {"nonconformance": True}
    assert get(issue(admin, connection, Scope.ORDERS)[1]).json()["modules"] == {}


def test_switched_off_before_body_limit_auth_or_history(admin, connection, client):
    token, credential = issue(admin, connection, Scope.NC_OPEN)
    path = reverse("inbound:nc-open")
    for secure in (True, False):
        response = client.post(
            path,
            data=b"{}",
            content_type="application/json",
            secure=secure,
            HTTP_AUTHORIZATION=f"Bearer {credential}",
            CONTENT_LENGTH=str(20 * 1024 * 1024),
        )
        assert response.status_code == 404 and response.json() == {"error": "not_found"}
        assert "no-store" in response["Cache-Control"]
    assert Window.objects.get(token=token).calls == 0
    assert not Activity.objects.exists() and not Receipt.objects.exists()


def test_refusals_are_bounded_and_generic(admin, connection, client):
    token, credential = issue(admin, connection, Scope.LINKS)
    url = reverse("inbound:ticket-link")
    headers = dict(secure=True, HTTP_AUTHORIZATION=f"Bearer {credential}")
    assert client.post(url, data={}, content_type="application/json", **headers).status_code == 400
    headers["HTTP_IDEMPOTENCY_KEY"] = "TEST"
    for raw, expected in [
        (b"{}", 400),
        (b"[]", 400),
        (b"bad-utf8-\xff", 400),
        (b'{"x": {"a": 1,"a": 2}}', 400),
        (b'{"x":NaN}', 400),
        (b" " * (BODY_LIMIT + 1), 413),
    ]:
        response = client.post(url, data=raw, content_type="application/json", **headers)
        assert response.status_code == expected
        assert set(response.json()) == {"error"}
        assert "no-store" in response["Cache-Control"]
    assert client.post(url, data=b"{}", content_type="text/plain", **headers).status_code == 415
    assert client.get(url, **headers).status_code == 405
    assert get(credential, QUERY_STRING="key=one&key=two").status_code == 400
    assert client.get(reverse("inbound:order-list"), **headers).status_code == 403
    assert Activity.objects.count() == Window.objects.get(token=token).calls
    assert not Activity.objects.exclude(outcome="refused", idempotency_key="").exists()
    assert not Receipt.objects.exists()


@endpoint("test.change", Scope.LINKS, method="POST", mutation=True)
def change(call, data):
    call.require(Scope.LINKS)
    if not call.connection.allow_person_links:
        raise PermissionDenied
    if call.replay:
        return None
    if data.get("fail"):
        ExternalSystem.objects.create(key="rollback", name="Rollback")
        raise ValidationError("This change must roll back.")
    return Result({"accepted": 1}, status=201, ticket_ids=[7, 8])


def send(credential, body=b"{}", path="/test/"):
    request = RequestFactory().post(
        path,
        data=body,
        content_type="application/json",
        secure=True,
        HTTP_AUTHORIZATION=f"Bearer {credential}",
        HTTP_IDEMPOTENCY_KEY="attempt-1",
    )
    return change(request)


def test_shared_receipt_rechecks_grants_and_rolls_back_with_domain(admin, connection):
    first, first_key = issue(admin, connection, Scope.LINKS)
    second, second_key = issue(admin, connection, Scope.LINKS)
    services.set_policy(
        actor=admin,
        connection_id=connection.pk,
        expected_revision=1,
        allow_person_links=True,
        reason="Approved",
    )
    assert send(first_key, b'{"fail":true}').status_code == 400
    assert not ExternalSystem.objects.filter(key="rollback").exists()
    assert not Receipt.objects.exists()
    created = send(first_key)
    assert created.status_code == 201
    assert send(second_key).content == created.content
    receipt = Receipt.objects.get()
    assert receipt.activity.token == first and receipt.activity.ticket_ids == [7, 8]
    assert Activity.objects.get(outcome="replayed").token == second
    assert send(first_key, b"{ }").status_code == 409
    assert send(first_key, path="/different/").status_code == 409
    services.set_policy(
        actor=admin, connection_id=connection.pk, expected_revision=2, reason="Approval ended"
    )
    assert send(first_key).status_code == 403
    change_event = AuditEvent.objects.get(action="inbound.changed")
    assert change_event.actor == connection.account and change_event.after == {
        "token_id": str(first.pk),
        "system_id": connection.system_id,
        "operation": "test.change",
        "ticket_ids": [7, 8],
        "nc_ids": [],
        "idempotency_key": "attempt-1",
    }
    with pytest.raises(DatabaseError), transaction.atomic():
        receipt.delete()


def parallel(action):
    start = Barrier(2, timeout=15)

    def run():
        try:
            start.wait()
            return action()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(run) for _ in range(2)]
        return [job.result(timeout=20) for job in jobs]


@pytest.mark.django_db(transaction=True)
def test_concurrent_issuance_and_rate_accounting(admin, connection, monkeypatch):
    token, key = issue(admin, connection, Scope.LINKS)

    def issue_again():
        try:
            issue(admin, connection, Scope.LINKS)
        except ValidationError:
            return False
        return True

    assert sorted(parallel(issue_again)) == [False, True]
    assert connection.tokens.count() == 2
    monkeypatch.setattr(auth, "CALLS_PER_MINUTE", 1)
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    assert sorted(parallel(lambda: get(key).status_code)) == [200, 429]
    assert Window.objects.get(token=token).calls == 1
    now += timedelta(minutes=1)
    assert get(key).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_waiting_request_rechecks_revocation(admin, connection, monkeypatch):
    token, key = issue(admin, connection, Scope.LINKS)
    waiting = Event()
    original = auth.lock_system

    def reach_gate(*args, **kwargs):
        waiting.set()
        original(*args, **kwargs)

    monkeypatch.setattr(auth, "lock_system", reach_gate)

    def request():
        try:
            return get(key).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            services.lock_system(connection.system_id)
            future = pool.submit(request)
            assert waiting.wait(timeout=10)
            services.revoke_token(actor=admin, token_id=token.pk, reason="Rotate")
        assert future.result(timeout=10) == 401
    assert not Activity.objects.exists()
