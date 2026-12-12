"""Synthetic grants, with no browser, metadata requests or external clients."""

import base64
import hashlib
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import transaction
from django.utils import timezone

from accounts.acting import close_access
from accounts.models import CompromisedPassword, User
from assistants import authorization, base, clients, registry
from assistants.models import Activity, Client, Connection, Credential, DeskAction, Policy
from clients.models import Client as Organization
from clients.models import PortalAccess
from core import demo
from core.models import AuditEvent, SecondFactorRule
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction

pytestmark = pytest.mark.django_db

ISSUER = "https://lab.example"
RESOURCE = ISSUER + "/mcp"
CALLBACK = "https://assistant.example/callback"
CLIENT = "example-reader"
VERIFIER = "synthetic.verifier~for-the_example_reader." * 2


def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


@pytest.fixture
def choice(settings):
    settings.PUBLIC_URL = ISSUER
    settings.ASSISTANT_DEMO_CLIENTS = ()
    user = User.objects.create_user("reader", "reader@example.invalid")
    user.groups.add(Group.objects.get_or_create(name="technical")[0])
    policy = Policy.objects.create(
        is_enabled=True,
        roles=["technical"],
        groups=["tickets"],
        classes=["text"],
        revision=3,
        changed_by=user,
    )
    Client.objects.create(
        client_id=CLIENT,
        name="Example Assistant",
        redirect_uris=[CALLBACK, CALLBACK + "-two"],
        changed_by=user,
    )
    resolved = clients.resolve(CLIENT, policy)
    return {
        "user": user,
        "client": resolved,
        "challenge": challenge(VERIFIER),
        "redirect_uri": CALLBACK,
        "tools": registry.offer(user, policy, resolved).tools,
        "classes": ("facts",),
        "patient": False,
        "expected_revision": policy.revision,
    }


def exchange(code, **changes):
    args = dict(client_id=CLIENT, resource=RESOURCE, verifier=VERIFIER, redirect_uri=CALLBACK)
    return authorization.exchange(code=code, **(args | changes))


def renew(tokens, **changes):
    args = dict(client_id=CLIENT, resource=RESOURCE)
    return authorization.renew(refresh_token=tokens["refresh_token"], **(args | changes))


@transaction.atomic
def call(tokens):
    return authorization.authorize_call(tokens["access_token"])


@pytest.fixture
def issued(choice):
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    assert connection and tokens
    return connection, tokens


def test_approved_subset_and_content_free_history(choice):
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    connection.refresh_from_db()
    assert connection.user == choice["user"]
    assert connection.resource == RESOURCE
    assert connection.classes == ["facts"]
    assert connection.tools == list(choice["tools"])
    assert not connection.patient
    assert connection.last_used_at is None
    assert connection.expires_at - connection.approved_at == timedelta(days=30)
    assert tokens["expires_in"] == 900
    assert tokens["scope"] == "mcp:read" and tokens["token_type"] == "Bearer"
    raw = [code, tokens["access_token"], tokens["refresh_token"]]
    assert set(connection.credentials.values_list("digest", flat=True)) == {
        hashlib.sha256(item.encode()).hexdigest() for item in raw
    }
    assert connection.credentials.get(kind="code").used_at
    history = Activity.objects.order_by("pk")
    assert list(history.values_list("action", flat=True)) == ["approval", "token"]
    for row in history:
        assert row.connection == connection and row.client_name == connection.client_name
        assert row.account == row.actor == connection.user
    saved = repr(list(history.values())) + repr(list(connection.credentials.values()))
    assert all(item not in saved for item in [*raw, VERIFIER])


def test_request_and_separate_approval_are_both_required_for_each_action(choice):
    Policy.objects.update(actions=DeskAction.values)
    request = choice | {"requested_actions": DeskAction.values}
    for options in (choice, request):
        row, code = authorization.approve(**options)
        assert row.tools == list(choice["tools"])
        assert exchange(code)["scope"] == "mcp:read"
    row, code = authorization.approve(**request, approved_actions=[DeskAction.NOTE])
    assert row.tools == [*choice["tools"], DeskAction.NOTE]
    tokens = exchange(code, scope="mcp:add_internal_note mcp:read")
    assert tokens["scope"] == "mcp:read mcp:add_internal_note"
    assert renew(tokens)["scope"] == tokens["scope"]


def test_cannot_approve_an_unrequested_unavailable_or_wrong_audience_action(choice):
    Policy.objects.update(actions=DeskAction.values)
    requested = {"requested_actions": [DeskAction.NOTE]}
    for changes in (
        {"tools": [*choice["tools"], DeskAction.NOTE]},
        {"approved_actions": [DeskAction.NOTE]},
        requested | {"approved_actions": [DeskAction.TAKE]},
        requested | {"approved_actions": [DeskAction.NOTE, DeskAction.NOTE]},
        {"requested_actions": [DeskAction.REPLY], "approved_actions": [DeskAction.REPLY]},
    ):
        assert authorization.approve(**(choice | changes)) == (None, None)
    Policy.objects.update(actions=[])
    assert authorization.approve(**choice, **requested, approved_actions=[DeskAction.NOTE]) == (
        None,
        None,
    )
    assert not Connection.objects.exists()


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_revision": 2},
        {"redirect_uri": CALLBACK + "/"},
        {"challenge": challenge(VERIFIER) + "="},
        {"challenge": None},
        {"tools": ["unavailable"]},
        {"tools": []},
        {"classes": ["text"]},
        {"classes": ["facts", "links"]},
        {"classes": ["facts", "patient"]},
        {"classes": ["facts", "facts"]},
        {"patient": True},
        {"patient": "no"},
    ],
)
def test_refuse_unavailable_or_invalid_choices(choice, changes):
    assert authorization.approve(**(choice | changes)) == (None, None)
    assert not Connection.objects.exists()
    refusal = Activity.objects.get()
    assert refusal.action == "refusal" and refusal.outcome == "denied"
    assert refusal.account == choice["user"]


@pytest.mark.parametrize("change", ["inactive", "role", "registration", "name", "issuer", "off"])
def test_approval_rechecks_identity_policy_and_client(choice, settings, change):
    user = choice["user"]
    if change == "inactive":
        User.objects.filter(pk=user.pk).update(is_active=False)
    elif change == "role":
        user.groups.clear()
    elif change == "registration":
        choice["client"] = replace(choice["client"], registration_id=None)
    elif change == "name":
        Client.objects.update(name="A new name")
    elif change == "issuer":
        settings.PUBLIC_URL = ""
    else:
        Policy.objects.update(is_enabled=False)
    assert authorization.approve(**choice) == (None, None)
    assert not Connection.objects.exists()


def test_demo_requires_an_explicit_id_on_approval_and_on_use(choice, settings):
    AuditEvent.objects.create(
        actor=choice["user"], action=demo.SEAL_ACTION, object_type="core.lab", object_id="1"
    )
    assert authorization.approve(**choice) == (None, None)
    settings.ASSISTANT_DEMO_CLIENTS = (CLIENT,)
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    assert call(tokens)[2] == 0
    settings.ASSISTANT_DEMO_CLIENTS = ()
    assert call(tokens)[2] == 401
    connection.refresh_from_db()
    assert connection.ended_at


def test_metadata_host_approval_is_separate_and_stays_ended_on_removal(choice):
    Policy.objects.update(metadata_hosts=["assistant.example"])
    client_id = "https://assistant.example/client.json"
    choice["client"] = clients.Resolved(client_id, "Example public assistant", (CALLBACK,))
    assert authorization.approve(**(choice | {"patient": True})) == (None, None)
    connection, code = authorization.approve(**choice)
    tokens = exchange(code, client_id=client_id)
    assert call(tokens)[2] == 0
    Policy.objects.update(metadata_hosts=[])
    assert call(tokens)[2] == 401
    Policy.objects.update(metadata_hosts=["assistant.example"])
    assert renew(tokens, client_id=client_id) is None
    connection.refresh_from_db()
    assert connection.ended_at


def test_only_the_bound_client_callback_resource_and_verifier_can_exchange_once(choice):
    connection, code = authorization.approve(**choice)
    for changes in (
        {"client_id": "other"},
        {"redirect_uri": CALLBACK + "-two"},
        {"resource": RESOURCE + "/"},
        {"verifier": VERIFIER[::-1]},
    ):
        assert exchange(code, **changes) is None
    assert connection.credentials.count() == 1
    assert exchange(code)
    assert exchange(code) is None
    assert connection.credentials.count() == 3
    refusals = Activity.objects.filter(action="token", outcome="denied", connection=connection)
    assert refusals.count() == 5


@pytest.mark.parametrize("value", ["x" * 42, "x" * 129, " " * 43])
def test_matching_digest_still_requires_a_valid_verifier(choice, value):
    _, code = authorization.approve(**(choice | {"challenge": challenge(value)}))
    assert code
    assert exchange(code, verifier=value) is None


def test_code_and_access_stop_at_their_deadline(choice, monkeypatch):
    first, code = authorization.approve(**choice)
    now = first.approved_at + timedelta(minutes=5)
    monkeypatch.setattr(timezone, "now", lambda: now)
    assert exchange(code) is None
    _, fresh = authorization.approve(**choice)
    tokens = exchange(fresh)
    now += timedelta(minutes=15)
    assert call(tokens)[2] == 401
    assert renew(tokens)


def test_grant_expiry_caps_access_and_renewal_does_not_extend_idle_time(issued, monkeypatch):
    connection, tokens = issued
    idle_end = connection.approved_at + timedelta(days=7)
    now = idle_end - timedelta(seconds=13)
    monkeypatch.setattr(timezone, "now", lambda: now)
    refreshed = renew(tokens)
    assert refreshed["expires_in"] == 13
    connection.refresh_from_db()
    assert connection.last_used_at is None
    now = idle_end
    assert renew(refreshed) is None
    assert call(refreshed)[2] == 401
    connection.refresh_from_db()
    assert connection.ended_at == idle_end


def test_activity_never_extends_the_approved_end(choice, monkeypatch):
    Policy.objects.update(lifetime_days=1)
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    Policy.objects.update(lifetime_days=30)
    now = connection.approved_at + timedelta(days=1, seconds=-10)
    monkeypatch.setattr(timezone, "now", lambda: now)
    fresh = renew(tokens)
    assert fresh["expires_in"] == 10
    assert call(fresh)[2] == 0
    now += timedelta(seconds=10)
    assert call(fresh)[2] == 401
    assert renew(fresh) is None
    assert Activity.objects.filter(connection=connection, action="ended").count() == 1


def test_renewal_checks_client_and_resource_and_reuse_ends_every_token(issued):
    connection, tokens = issued
    assert renew(tokens, client_id="another") is None
    assert renew(tokens, resource=RESOURCE + "/") is None
    fresh = renew(tokens)
    assert fresh["refresh_token"] != tokens["refresh_token"]
    assert fresh["access_token"] != tokens["access_token"]
    assert call(fresh)[2] == 0
    assert renew(tokens) is None
    connection.refresh_from_db()
    assert connection.ended_at and connection.ended_by is None
    assert call(tokens)[2] == call(fresh)[2] == 401
    assert renew(fresh) is None
    assert Activity.objects.filter(connection=connection, action="ended").count() == 1


def test_malformed_and_unknown_inputs_are_never_recorded_as_actor_or_operation(choice):
    for value in ["", None, "z" * 43]:
        assert exchange(value) is None
        assert authorization.authorize_call(value) == (None, Policy.objects.get(), 401)
    assert Activity.objects.count() == 3
    assert not Activity.objects.exclude(
        action="token", outcome="denied", account=None, client_name="", operation=""
    ).exists()


@pytest.mark.parametrize("change", ["inactive", "role", "marked", "second_factor", "issuer"])
def test_access_and_refresh_use_current_account_and_deployment(issued, settings, change):
    connection, tokens = issued
    person = connection.user
    if change == "inactive":
        person.is_active = False
        person.save(update_fields=["is_active"])
    elif change == "role":
        person.groups.clear()
    elif change == "marked":
        admin = User.objects.create_user("admin", "admin@example.invalid")
        CompromisedPassword.objects.create(
            user=person, marked_by=admin, reason="Synthetic mark", password=person.password
        )
    elif change == "second_factor":
        SecondFactorRule.objects.create(pk=1, staff=True)
    else:
        settings.PUBLIC_URL = "https://other.example"
    assert call(tokens)[2] == 401
    assert renew(tokens) is None
    connection.refresh_from_db()
    assert connection.calls == 0 and connection.last_used_at is None


def test_patient_capability_is_rechecked_without_widening_consent(choice):
    user = choice["user"]
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename="view_patient_information"
    )
    Client.objects.update(
        allow_patient=True,
        agreement="Synthetic agreement",
        agreed_by=user,
        agreed_at=timezone.now(),
    )
    user.user_permissions.add(permission)
    offer = registry.offer(user, Policy.objects.get(), choice["client"])
    assert offer.patient
    choice["tools"] = offer.tools
    _, ordinary = authorization.approve(**choice)
    choice["patient"] = True
    connection, approved = authorization.approve(**choice)
    assert connection.patient and "patient" not in connection.classes
    ordinary_tokens, approved_tokens = exchange(ordinary), exchange(approved)

    def offered(tokens):
        with transaction.atomic():
            current, policy, status = authorization.authorize_call(tokens["access_token"])
            assert status == 0
            return {tool["name"] for tool in registry.list_tools(current, policy)}

    assert "patient_value" in offered(approved_tokens)
    assert "patient_value" not in offered(ordinary_tokens)
    user.user_permissions.remove(permission)
    assert authorization.approve(**choice) == (None, None)
    assert "patient_value" not in offered(approved_tokens)
    user.user_permissions.add(permission)
    assert "patient_value" in offered(approved_tokens)
    assert "patient_value" not in offered(ordinary_tokens)


def test_expired_portal_grant_refuses_calls_and_renewal(choice):
    organization = Organization.objects.create(name="Example Clinic")
    user = User.objects.create_user("portal", "portal@example.invalid", client=organization)
    grant = PortalAccess.objects.create(user=user, client=organization, whole_organization=True)
    Policy.objects.update(allow_portal=True)
    tools = registry.offer(user, Policy.objects.get(), choice["client"]).tools
    _, code = authorization.approve(**(choice | {"user": user, "tools": tools}))
    tokens = exchange(code)
    assert call(tokens)[2] == 0
    grant.ends_at = timezone.now() - timedelta(days=1)
    grant.save(update_fields=["ends_at"])
    assert call(tokens)[2] == 401
    assert renew(tokens) is None


def test_calls_share_the_current_minute_limit_across_rotation(issued, monkeypatch):
    connection, tokens = issued
    Policy.objects.update(calls_per_minute=1)
    first, policy, status = call(tokens)
    assert status == 0 and policy.calls_per_minute == 1
    assert first.calls == 1 and first.last_used_at == first.window_start
    fresh = renew(tokens)
    now = first.window_start + timedelta(seconds=59)
    monkeypatch.setattr(timezone, "now", lambda: now)
    limited, _, status = call(fresh)
    assert status == 429 and limited == connection
    assert limited.last_used_at == first.last_used_at
    now += timedelta(seconds=1)
    second, _, status = call(fresh)
    assert status == 0 and second.calls == 1 and second.last_used_at == now


def test_authorized_call_and_usage_count_share_the_callers_transaction(issued):
    connection, tokens = issued
    User.objects.filter(pk=connection.user_id).update(first_name="Updated")
    with transaction.atomic():
        current, _, status = call(tokens)
        assert status == 0 and current.user.first_name == "Updated"
        transaction.set_rollback(True)
    connection.refresh_from_db()
    assert not connection.calls and connection.last_used_at is None


def test_audit_failure_rolls_back_rotation(issued, monkeypatch):
    connection, tokens = issued

    def unavailable(*args, **kwargs):
        raise RuntimeError("Recording unavailable")

    monkeypatch.setattr(base, "record", unavailable)
    with pytest.raises(RuntimeError, match="Recording unavailable"):
        renew(tokens)
    assert connection.credentials.count() == 3
    assert not connection.credentials.get(kind=Credential.Kind.REFRESH).used_at


@pytest.mark.django_db(transaction=True)
def test_parallel_renewal_waits_then_ends_the_connection(issued):
    connection, tokens = issued
    pid = Future()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            fresh = renew(tokens)
            assert fresh
            worker = pool.submit(on_database_connection, pid, lambda: renew(tokens))
            assert waits_for_this_transaction(pid.result(5), worker)
        assert worker.result(10) is None
    connection.refresh_from_db()
    assert connection.ended_at
    assert connection.credentials.count() == 5
    assert Activity.objects.filter(action="refresh", outcome="allowed").count() == 1
    assert Activity.objects.filter(action="refresh", outcome="denied").count() == 1
    assert call(fresh)[2] == 401


@pytest.mark.django_db(transaction=True)
def test_call_queued_behind_role_removal_observes_the_committed_change(issued):
    connection, tokens = issued
    with pytest.raises(RuntimeError, match="one transaction"):
        authorization.authorize_call(tokens["access_token"])
    pid = Future()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            close_access([connection.user_id])
            worker = pool.submit(on_database_connection, pid, lambda: call(tokens))
            assert waits_for_this_transaction(pid.result(5), worker)
            connection.user.groups.clear()
        assert worker.result(10)[2] == 401
