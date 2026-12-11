"""Administrative changes and coverage checks against PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction
from django.urls import reverse

from accounts import grant_ends
from accounts.acting import try_hold_access
from accounts.models import User
from clients.models import Client
from core.concurrency import record_token
from core.models import AuditEvent
from locations.models import Region
from region_access import services
from region_access.models import (
    RegionGrant,
    RegionPolicy,
    hold_region_policy,
    region_access_enabled,
)
from teams.models import TeamMembership, ensure_default_team

pytestmark = pytest.mark.django_db


def account(name, role="technical", **fields):
    user = User.objects.create(username=name, email=f"{name}@example.test", **fields)
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def admin():
    return account("regional-admin", "admin")


@pytest.fixture
def north():
    return Region.objects.create(name="Northern coast")


def grant(admin, user, region=None, **kwargs):
    return services.add_grant(
        actor=admin,
        user_id=user.pk,
        region_id=region.pk if region else None,
        reason=" Cover the receiving desk. ",
        **kwargs,
    )


def turn_on(admin):
    return services.set_policy(
        actor=admin, is_enabled=True, expected_revision=1, reason="Regional teams ready."
    )


def test_coverage_uses_staff_roles_and_live_grants_including_the_admin(admin, north):
    team = ensure_default_team()
    TeamMembership.objects.create(team=team, user=account("team-member"))
    grant(admin, account("named-region"), north)
    grant(admin, account("all-regions"))
    account("disabled", is_active=False)
    account("portal", role="admin", client=Client.objects.create(name="Example clinic"))
    account("console", role=None, is_staff=True, is_superuser=True)
    expired = account("expired")
    row = RegionGrant.objects.create(
        user=expired,
        granted_by=admin,
        region=north,
        ends_at=grant_ends.end_of(grant_ends.database_today() - timedelta(days=1)),
    )
    assert RegionGrant.objects.current().filter(pk=row.pk).exists()
    assert not RegionGrant.objects.in_force().filter(pk=row.pk).exists()
    assert list(services.uncovered_staff()) == [expired, admin]
    with pytest.raises(ValidationError, match="every active staff"):
        turn_on(admin)
    assert not region_access_enabled()
    assert not RegionPolicy.objects.exists()
    assert not AuditEvent.objects.filter(action=services.POLICY_CHANGED).exists()


def test_off_until_audited_switch_checked_again_for_stale_edits(admin):
    assert not region_access_enabled()
    grant(admin, admin)
    with pytest.raises(ValidationError, match="reason"):
        services.set_policy(actor=admin, is_enabled=True, expected_revision=1, reason=" ")
    saved = turn_on(admin)
    assert saved.revision == 2 and region_access_enabled()
    audit = AuditEvent.objects.get(action=services.POLICY_CHANGED)
    assert audit.actor == admin and audit.reason == "Regional teams ready."
    assert audit.before == {"is_enabled": False} and audit.after == {"is_enabled": True}
    with pytest.raises(ValidationError, match="Reload"):
        services.set_policy(actor=admin, is_enabled=False, expected_revision=1, reason="Old form")
    services.set_policy(actor=admin, is_enabled=False, expected_revision=2, reason="Pause")
    assert not region_access_enabled()
    assert RegionGrant.objects.in_force().exists()


def test_named_grants_exclude_every_region_until_removed(admin, north):
    user = account("reader")
    first = grant(admin, user, north)
    second = grant(admin, user, Region.objects.create(name="Southern coast"))
    with pytest.raises(ValidationError, match="already listed"):
        grant(admin, user, north)
    with pytest.raises(ValidationError, match="existing grants"):
        grant(admin, user)
    for row in (first, second):
        services.revoke_grant(
            actor=admin,
            user_id=user.pk,
            grant_id=row.pk,
            original_state=record_token(row),
            reason="Transfer to central service.",
        )
        row.refresh_from_db()
        assert row.revoked_by == admin and row.revoked_at
        event = AuditEvent.objects.get(action=services.REVOKED, object_id=row.pk)
        assert event.reason == "Transfer to central service." and event.before["user_id"] == user.pk
    every = grant(admin, user)
    assert every.region_name == "Every region"
    assert list(RegionGrant.objects.in_force()) == [every]
    assert RegionGrant.objects.count() == 3
    with pytest.raises(ValidationError, match="existing grants"):
        grant(admin, user, north)


def test_end_change_and_old_removal_form_preserve_the_record(admin, north):
    user = account("night-desk")
    day = grant_ends.later_today()
    row = grant(admin, user, north, last_day=day)
    assert row.ends_at == grant_ends.end_of(day)
    event = AuditEvent.objects.get(action=services.GRANTED)
    assert event.reason == "Cover the receiving desk."
    assert event.after["region_name"] == north.name and event.after["region_id"] == north.pk
    assert event.after["granted_at"] == grant_ends.iso(row.granted_at)
    assert event.after["granted_by_id"] == admin.pk and event.after["last_day"] == str(day)
    old = dict(user_id=user.pk, grant_id=row.pk, original_state=record_token(row))
    other = account("coordinator", "admin")
    services.change_end(
        actor=other, **old, shown_day=day, last_day=None, reason="Transferred permanently."
    )
    row.refresh_from_db()
    assert row.ends_at is None and row.granted_by == admin
    change = AuditEvent.objects.get(action=services.END_CHANGED)
    assert change.actor == other
    assert change.before == event.after and change.after["ends_at"] is None
    with pytest.raises(ValidationError, match="changed"):
        services.revoke_grant(actor=admin, **old, reason="Old form")
    assert RegionGrant.objects.in_force().filter(pk=row.pk).exists()


def test_rechecks_eligibility_and_permission_under_the_locks(admin, north):
    for person in (
        account("roleless", None),
        account("inactive", is_active=False),
        account("external", client=Client.objects.create(name="Clinic")),
    ):
        with pytest.raises(ValidationError, match="active staff"):
            grant(admin, person)
    with pytest.raises(ValidationError, match="active region"):
        grant(admin, admin, Region.objects.create(name="Closed", is_active=False))
    with pytest.raises(ValidationError, match="later day"):
        grant(admin, admin, last_day=grant_ends.today() - timedelta(days=1))
    with pytest.raises(ValidationError, match="within"):
        grant(admin, admin, last_day=grant_ends.latest_day(grant_ends.today()) + timedelta(days=1))
    stale = User.objects.prefetch_related("groups").get(pk=admin.pk)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        grant(stale, account("new-worker"), north)
    with pytest.raises(PermissionDenied):
        turn_on(stale)
    assert not RegionGrant.objects.exists()


def test_audit_failure_rolls_back_grant_and_setting(admin, monkeypatch):
    TeamMembership.objects.create(team=ensure_default_team(), user=admin)

    def fail(**kwargs):
        raise RuntimeError("Audit write failed")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit"):
        grant(admin, admin)
    with pytest.raises(RuntimeError, match="Audit"):
        turn_on(admin)
    assert not RegionGrant.objects.exists() and not RegionPolicy.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["remove_team", "add_role", "add_role_reverse"])
def test_enabling_waits_for_staff_changes_then_checks_again(admin, change):
    team = ensure_default_team()
    TeamMembership.objects.create(team=team, user=admin)
    person = account("sender", "technical" if change == "remove_team" else None)
    role = Group.objects.get_or_create(name="technical")[0]
    if change == "remove_team":
        membership = TeamMembership.objects.create(team=team, user=person)
    assert not services.uncovered_staff().exists()
    backend = Queue()

    def enable():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                backend.put(cursor.fetchone()[0])
            turn_on(admin)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            if change == "remove_team":
                membership.delete()
            elif change == "add_role":
                person.groups.add(role)
            else:
                role.user_set.add(person)
            result = pool.submit(enable)
            pid = backend.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                if cursor.fetchone()[0]:
                    break
                sleep(0.01)
            else:
                pytest.fail("Policy change did not wait for the staff change.")
        with pytest.raises(ValidationError, match="every active staff"):
            result.result(timeout=5)
    assert not region_access_enabled()


@pytest.mark.django_db(transaction=True)
def test_job_gate_skips_policy_change_and_grant_removal(admin):
    person = account("operator")
    row = grant(admin, person)

    def available():
        try:
            with transaction.atomic():
                return try_hold_access([person.pk])
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            hold_region_policy(exclusive=True)
            assert not pool.submit(available).result(timeout=5)
        with transaction.atomic():
            services.revoke_grant(
                actor=admin,
                user_id=person.pk,
                grant_id=row.pk,
                original_state=record_token(row),
                reason="New assignment",
            )
            assert not pool.submit(available).result(timeout=5)
        assert pool.submit(available).result(timeout=5)


@pytest.mark.parametrize("role", ["supervisor", "technical", None])
def test_only_admin_can_open_or_post_setup(client, role):
    client.force_login(account("reader", role, is_superuser=True, is_staff=True))
    for name in ("overview", "policy-edit", "grant-add", "grant-edit", "grant-remove"):
        args = [999] if name in ("grant-edit", "grant-remove") else []
        url = reverse(f"region_access:{name}", args=args)
        assert client.get(url).status_code == 403
        if name != "overview":
            assert client.post(url).status_code == 403


def test_overview_and_form_check_coverage_again_when_saving(client, admin):
    client.force_login(admin)
    url = reverse("region_access:overview")
    policy = reverse("region_access:policy-edit")
    former = account("former", is_active=False)
    response = client.get(url)
    assert response.context["missing"] == [admin]
    assert former.username not in response.content.decode()
    assert "disabled aria-describedby" in response.content.decode()
    grant(admin, admin)
    revision = client.get(policy).context["form"].initial["expected_revision"]
    new = account("new-technical")
    data = {"is_enabled": "on", "reason": "Teams ready", "expected_revision": revision}
    response = client.post(policy, data)
    assert response.status_code == 200
    assert new.username in response.content.decode() and "Teams ready" in response.content.decode()
    assert not region_access_enabled()
    TeamMembership.objects.create(user=new, team=ensure_default_team())
    assert client.post(policy, data).url == url
    assert region_access_enabled()
    assert "Turned on" in client.get(url).content.decode()


def test_dialog_explicit_choice_and_end_and_removal(client, admin, north):
    client.force_login(admin)
    user = account("team-cover")
    url = reverse("region_access:grant-add")
    response = client.get(url, {"user": user.pk}, HTTP_X_VR_FORM="1")
    assert response.status_code == 200 and user.username in response.content.decode()
    assert north.name in response.content.decode()
    data = {"user": user.pk, "reason": "Office coverage"}
    assert "region" in client.post(url, data).context["form"].errors
    assert not RegionGrant.objects.exists()
    data["region"] = "every"
    assert client.post(url, data).url == reverse("region_access:overview")
    row = RegionGrant.objects.get()
    assert row.region_id is None
    url = reverse("region_access:grant-edit", args=[row.pk])
    old = client.get(url).context["form"].initial["original_state"]
    day = grant_ends.later_today() + timedelta(days=1)
    data = {"last_day": str(day), "reason": "Temporary cover", "original_state": old}
    assert client.post(url, data).status_code == 302
    row.refresh_from_db()
    assert row.ends_at == grant_ends.end_of(day)
    assert "changed" in client.post(url, data).content.decode()
    response = client.get(reverse("region_access:overview"))
    assert str(day) in response.content.decode() and user.username in response.content.decode()
    url = reverse("region_access:grant-remove", args=[row.pk])
    token = client.get(url).context["form"].initial["original_state"]
    assert client.post(url, {"reason": "Cover over", "original_state": token}).status_code == 302
    assert not RegionGrant.objects.current().exists()
    assert client.get(url).status_code == 404


@pytest.mark.confirmation
def test_region_access_changes_ask_for_identity_confirmation(client, admin):
    password = "Synthetic long phrase for this example"
    admin.set_password(password)
    admin.save(update_fields=["password"])
    client.force_login(admin)
    url = reverse("region_access:grant-add")
    data = {"user": admin.pk, "region": "every", "reason": "Office coverage"}
    response = client.post(url, data)
    assert "confirm_password" in response.context["form"].errors
    assert not RegionGrant.objects.exists()
    assert client.post(url, {**data, "confirm_password": password}).status_code == 302
    row = RegionGrant.objects.get()
    urls = [
        reverse("region_access:policy-edit"),
        reverse("region_access:grant-edit", args=[row.pk]),
        reverse("region_access:grant-remove", args=[row.pk]),
    ]
    for page in urls:
        assert "confirm_password" not in client.get(page).context["form"].fields
    client.logout()
    client.force_login(admin)
    for page in urls:
        assert "confirm_password" in client.get(page).context["form"].fields
