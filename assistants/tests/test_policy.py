"""Assistant access is off until an administrator makes an audited choice."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from assistants import base, policy
from assistants.models import Activity, Client, Connection, DeskAction, Policy
from clients.models import Client as Organization
from core.models import AuditEvent

pytestmark = pytest.mark.django_db

HOST = "assistant.example"
ID = f"https://{HOST}/client.json"
CALLBACK = f"https://{HOST}/return"
REASON = "Review of the service for the support team"
REGISTRATION = {
    "name": "Example reader",
    "client_id": ID,
    "redirect_uris": [CALLBACK],
    "is_active": True,
    "allow_patient": False,
    "agreement": "",
}
POST = {
    "is_enabled": "on",
    "roles": ["technical"],
    "lifetime_days": "90",
    "idle_days": "30",
    "calls_per_minute": "1",
    "metadata_hosts": "Assistant.example\nassistant.example",
    "groups": ["tickets"],
    "classes": ["links"],
    "expected_revision": 0,
    "reason": REASON,
}


def account(name, role=None, **kwargs):
    user = User.objects.create_user(name, f"{name}@example.invalid", **kwargs)
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def admin():
    return account("owner", "admin")


def update(admin, **changes):
    old = base.current_policy()
    return policy.save_policy(
        actor=admin,
        expected_revision=old.revision,
        reason=REASON,
        new={**policy.values(old, policy.POLICY_FIELDS), **changes},
    )


def register(admin, client=None, **changes):
    before = policy.values(client, policy.CLIENT_FIELDS) if client else REGISTRATION
    policy.save_client(
        actor=admin,
        pk=client.pk if client else None,
        expected_revision=client.revision if client else 0,
        reason=REASON,
        new={**before, **changes},
    )
    return Client.objects.get(client_id=before["client_id"])


def connect(user, registration=None, **kwargs):
    return Connection.objects.create(
        user=user,
        registration=registration,
        client_id=ID,
        client_name=REGISTRATION["name"],
        resource="https://lab.example/mcp",
        redirect_uri=CALLBACK,
        expires_at=timezone.now() + timedelta(days=30),
        **kwargs,
    )


def test_removing_audience_then_host_then_switch_ends_only_affected_connections(admin):
    update(
        admin,
        is_enabled=True,
        roles=["admin", "technical"],
        allow_portal=True,
        metadata_hosts=[HOST],
    )
    tech = account("lab", "technical")
    portal = account("customer", client=Organization.objects.create(name="Sample"))
    for user in (admin, tech, portal):
        connect(user)
    update(admin, roles=["admin"], allow_portal=False)
    assert list(Connection.objects.filter(ended_at=None).values_list("user", flat=True)) == [
        admin.pk
    ]
    update(admin, metadata_hosts=[])
    assert not Connection.objects.filter(ended_at=None).exists()
    registered = register(admin)
    connect(admin, registered)
    update(admin, is_enabled=False)
    update(admin, is_enabled=True)
    assert Connection.objects.filter(ended_by=admin, end_reason=REASON).count() == 4
    assert Activity.objects.filter(actor=admin, action=Activity.Action.ENDED).count() == 4


def test_removing_an_action_or_tickets_ends_affected_grants_permanently(admin):
    update(
        admin,
        is_enabled=True,
        roles=["admin"],
        allow_portal=True,
        metadata_hosts=[HOST],
        groups=["tickets"],
        actions=DeskAction.values,
    )
    portal = account("writer", client=Organization.objects.create(name="Sample"))
    notes = connect(admin, tools=["get_ticket", DeskAction.NOTE, DeskAction.TAKE])
    take = connect(admin, tools=[DeskAction.TAKE])
    reply = connect(portal, tools=[DeskAction.REPLY])
    reader = connect(admin, tools=["get_ticket"])
    update(admin, actions=[DeskAction.TAKE, DeskAction.REPLY])
    assert Connection.objects.get(ended_at__isnull=False) == notes
    update(admin, actions=DeskAction.values)
    assert Connection.objects.get(pk=notes.pk).ended_by == admin

    update(admin, groups=[])
    assert base.current_policy().actions == []
    update(admin, groups=["tickets"], actions=DeskAction.values)
    assert Connection.objects.get(ended_at=None) == reader
    assert set(Connection.objects.filter(ended_by=admin, end_reason=REASON)) == {
        notes,
        take,
        reply,
    }
    assert Activity.objects.filter(actor=admin, action=Activity.Action.ENDED).count() == 3


def test_only_known_distinct_ticket_actions_can_be_enabled(admin):
    for actions in (None, DeskAction.NOTE, ["other"], [DeskAction.NOTE] * 2, [["take_ticket"]]):
        with pytest.raises(ValidationError, match="actions"):
            update(admin, groups=["tickets"], actions=actions)
    assert not Policy.objects.exists()


def test_older_settings_callers_preserve_the_action_choices(admin):
    update(admin, groups=["tickets"], actions=[DeskAction.NOTE])
    stored = base.current_policy()
    draft = policy.values(stored, policy.POLICY_FIELDS)
    del draft["actions"]
    policy.save_policy(
        actor=admin,
        expected_revision=stored.revision,
        new={**draft, "idle_days": 14},
        reason=REASON,
    )
    assert base.current_policy().actions == [DeskAction.NOTE]


@pytest.mark.parametrize(
    "actions", [(DeskAction.NOTE, DeskAction.TAKE), (DeskAction.LOG, DeskAction.RAISE)]
)
def test_settings_require_tickets_and_save_the_individual_action_choices(admin, client, actions):
    client.force_login(admin)
    edit = reverse("assistants:edit")
    draft = {**POST, "actions": list(reversed(actions)), "allow_portal": "on"}
    response = client.post(edit, {**draft, "groups": []})
    form = response.context["form"]
    assert "Tickets" in form.errors["actions"][0]
    assert form["actions"].value() == draft["actions"]
    assert not Policy.objects.exists()

    overview = reverse("assistants:settings")
    assert client.post(edit, draft).url == overview
    actions = list(actions)
    assert base.current_policy().actions == actions
    event = AuditEvent.objects.get(action=policy.POLICY_ACTION)
    assert event.before["actions"] == [] and event.after["actions"] == actions
    assert client.get(edit).context["form"]["actions"].value() == actions
    response = client.get(overview)
    assert response.context["action_names"] == [item.label for item in actions]
    assert "Look-ups and actions" in response.text
    lookups = {row["name"]: row for row in response.context["catalog"]}
    for name, action in (
        ("ticket_categories", DeskAction.LOG),
        ("portal_get_service", DeskAction.RAISE),
    ):
        assert lookups[name]["enabled"] == (action in actions)
        assert f"Included with “{action.label}” approval." in response.text


def test_intake_actions_end_only_the_connections_that_approved_them(admin):
    update(
        admin,
        is_enabled=True,
        roles=["admin"],
        allow_portal=True,
        groups=["tickets"],
        actions=[DeskAction.LOG, DeskAction.RAISE],
    )
    portal = account("writer", client=Organization.objects.create(name="Sample"))
    log = connect(admin, tools=[DeskAction.LOG, "ticket_categories"])
    raise_ticket = connect(portal, tools=[DeskAction.RAISE, "portal_get_service"])
    reader = connect(admin, tools=["get_ticket"])

    update(admin, actions=[DeskAction.RAISE])
    assert set(Connection.objects.filter(ended_at=None)) == {raise_ticket, reader}

    update(admin, actions=[DeskAction.LOG])
    assert set(Connection.objects.filter(ended_by=admin, end_reason=REASON)) == {
        log,
        raise_ticket,
    }


def test_longer_limits_do_not_revive_inactive_connections(admin):
    update(admin, is_enabled=True, roles=["admin"], metadata_hosts=[HOST])
    stale = connect(admin, approved_at=timezone.now() - timedelta(days=8))
    fresh = connect(admin)
    update(admin, idle_days=14)
    assert Connection.objects.get(pk=stale.pk).ended_at
    assert not Connection.objects.get(pk=fresh.pk).ended_at


def test_agreement_attaches_to_one_registration_and_withdrawal_ends_patient_grants(admin):
    update(admin, is_enabled=True, roles=["admin"], metadata_hosts=[HOST])
    old = connect(admin)
    statement = "The laboratory has a written agreement for patient data sent to Example."
    manual = register(admin, agreement=statement)
    assert Connection.objects.get(pk=old.pk).ended_at
    assert manual.agreed_by == admin and manual.agreed_at and not manual.allow_patient
    actor = account("second", "admin")
    manual = register(actor, manual, allow_patient=True)
    assert manual.agreed_by == admin and manual.allow_patient
    patient = connect(admin, manual, patient=True)
    ordinary = connect(admin, manual)
    manual = register(actor, manual, agreement="", allow_patient=False)
    assert manual.agreed_by is None and manual.agreed_at is None
    assert Connection.objects.get(pk=patient.pk).ended_by == actor
    assert not Connection.objects.get(pk=ordinary.pk).ended_at
    change = AuditEvent.objects.filter(action=policy.CLIENT_ACTION).last()
    assert change.before["agreement"] == statement
    assert change.before["agreed_by"] == admin.pk and change.after["agreement"] == ""
    assert change.actor == actor and change.reason == REASON
    assert base.current_policy().changed_by == admin
    manual = register(actor, manual, redirect_uris=["https://example.org/new"])
    assert Connection.objects.get(pk=ordinary.pk).ended_at
    with pytest.raises(ValidationError):
        register(actor, manual, client_id="different")


def test_administrator_and_expected_revision_rechecked_under_lock(admin):
    register(admin)
    with pytest.raises(ValidationError, match="changed while"):
        policy.save_policy(actor=admin, expected_revision=0, new={}, reason=REASON)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        update(admin, is_enabled=True)
    with pytest.raises(PermissionDenied):
        register(admin, client_id="another")


def test_failed_audit_rolls_back_every_end(admin, monkeypatch):
    update(admin, is_enabled=True, roles=["admin"], metadata_hosts=[HOST])
    connect(admin)

    def refuse(**kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(policy, "record_event", refuse)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        update(admin, is_enabled=False)
    assert base.current_policy().is_enabled
    assert not Connection.objects.get().ended_at
    assert not Activity.objects.exists()


@pytest.mark.confirmation
def test_settings_defaults_confirmation_bounds_and_stale_edit(admin, client):
    password = "test-confirm-policy"
    admin.set_password(password)
    admin.save(update_fields=["password"])
    client.force_login(admin)
    overview = reverse("assistants:settings")
    edit = reverse("assistants:edit")
    response = client.get(overview)
    assert response.status_code == 200 and not Policy.objects.exists()
    shown = response.context["settings"]
    assert not (shown.is_enabled or shown.allow_portal or shown.roles or shown.metadata_hosts)
    assert not (shown.groups or shown.classes or shown.actions)
    assert (shown.lifetime_days, shown.idle_days, shown.calls_per_minute) == (30, 7, 60)
    assert "confirm_password" in client.post(edit, POST).context["form"].errors
    assert not Policy.objects.exists()
    invalid = {
        **POST,
        "confirm_password": password,
        "roles": ["invalid"],
        "classes": ["patient"],
        "groups": ["unknown"],
        "idle_days": 31,
        "lifetime_days": 91,
        "calls_per_minute": 0,
        "reason": " ",
    }
    assert set(client.post(edit, invalid).context["form"].errors) == {
        "roles",
        "classes",
        "groups",
        "idle_days",
        "lifetime_days",
        "calls_per_minute",
        "reason",
    }
    assert (
        "metadata_hosts"
        in client.post(edit, {**POST, "metadata_hosts": "*.example"}).context["form"].errors
    )
    assert not Policy.objects.exists()
    assert client.post(edit, POST).url == overview
    stored = Policy.objects.get()
    assert stored.metadata_hosts == [HOST] and stored.roles == ["technical"]
    assert stored.classes == ["links"] and stored.groups == ["tickets"] and not stored.actions
    event = AuditEvent.objects.get(action=policy.POLICY_ACTION)
    assert event.actor == admin and event.reason == REASON
    assert event.before["roles"] == [] and event.after["roles"] == ["technical"]
    assert password not in str(event.after)
    assert not update(admin)
    stale = client.post(edit, {**POST, "idle_days": 28})
    assert "changed while" in stale.context["form"].non_field_errors()[0]
    assert stale.context["form"]["idle_days"].value() == "28"
    assert Policy.objects.get().idle_days == 30
    assert AuditEvent.objects.filter(action=policy.POLICY_ACTION).count() == 1


def test_registration_requires_valid_addresses_and_statement_before_permission(client, admin):
    client.force_login(admin)
    add = reverse("assistants:client-add")
    data = {
        **REGISTRATION,
        "redirect_uris": CALLBACK,
        "allow_patient": "on",
        "reason": REASON,
        "expected_revision": 0,
    }
    assert "agreement" in client.post(add, data).context["form"].errors
    bad = {**data, "redirect_uris": "http://app.example/path"}
    assert "redirect_uris" in client.post(add, bad).context["form"].errors
    assert not Client.objects.exists()
    data["agreement"] = "The lab has a written agreement covering patient information."
    assert client.post(add, data).url == reverse("assistants:settings")
    assert "client_id" in client.post(add, data).context["form"].errors
    manual = Client.objects.get()
    assert manual.allow_patient and manual.agreed_by == admin
    edit = reverse("assistants:client-edit", args=[manual.pk])
    assert client.get(edit).context["form"].fields["client_id"].disabled
    assert client.post(edit, data).context["form"].non_field_errors()


def test_non_admin_cannot_see_or_submit_assistant_settings(client):
    client.force_login(account("reviewer", "supervisor"))
    assert client.get(reverse("assistants:settings")).status_code == 403
    for route, args in (("edit", []), ("client-add", []), ("client-edit", [44])):
        url = reverse("assistants:" + route, args=args)
        assert client.get(url).status_code == 403
        assert client.post(url, POST).status_code == 403
    assert not Client.objects.exists() and not Policy.objects.exists()


def test_disabling_and_reactivating_never_restores_a_client_connection(admin):
    update(admin, is_enabled=True, roles=["admin"], metadata_hosts=[HOST])
    manual = register(admin)
    row = connect(admin, manual)
    inactive = register(admin, manual, is_active=False)
    register(admin, inactive, is_active=True)
    assert Connection.objects.get(pk=row.pk).ended_by == admin
    assert Activity.objects.get(connection=row).action == Activity.Action.ENDED


def test_no_unlisted_classes_or_unconfirmed_flags_at_the_service(admin):
    for change in ({"classes": ["patient"]}, {"groups": ["other"]}, {"allow_portal": "false"}):
        with pytest.raises(ValidationError):
            update(admin, **change)
    with pytest.raises(ValidationError):
        register(admin, allow_patient="yes")
    with pytest.raises(ValidationError):
        policy.save_policy(actor=admin, expected_revision=0, new={}, reason="  ")
    assert not Policy.objects.exists() and not Client.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_only_one_concurrent_first_save_and_its_audit_event_commit(admin):
    other = account("administrator", "admin")
    ready = Barrier(2)

    def submit(actor):
        try:
            draft = policy.values(base.current_policy(), policy.POLICY_FIELDS)
            ready.wait(timeout=10)
            policy.save_policy(
                actor=actor,
                expected_revision=0,
                reason=actor.username,
                new={**draft, "is_enabled": True},
            )
            return True
        except ValidationError as exc:
            assert "changed while" in exc.messages[0]
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(submit, (admin, other))) == [False, True]
    stored = Policy.objects.get()
    assert stored.revision == 1 and stored.is_enabled
    change = AuditEvent.objects.get(action=policy.POLICY_ACTION)
    assert change.reason == stored.changed_by.username and change.actor == stored.changed_by
