"""The laboratory's ticket access setting and the explicit grant to cross teams."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError

from accounts import grant_ends
from accounts.models import CapabilityEnd
from accounts.roles import ALL_TEAMS_CAPABILITY, has_capability
from accounts.tests.test_grant_ends import change
from core.models import AuditEvent
from teams import access
from teams.models import TeamPolicy, team_access_enabled

pytestmark = pytest.mark.django_db


def test_policy_changes_are_attributed_and_only_current_forms_can_save(admin, agent):
    assert access.policy().revision == 1
    assert not team_access_enabled() and not TeamPolicy.objects.exists()
    saved = access.set_policy(
        actor=admin, is_enabled=True, expected_revision=1, reason="  Separate support queues.  "
    )
    assert saved.revision == 2 and team_access_enabled()
    event = AuditEvent.objects.get(action=access.POLICY_CHANGED)
    assert event.actor == admin and event.reason == "Separate support queues."
    assert event.before == {"is_enabled": False} and event.after == {"is_enabled": True}
    with pytest.raises(ValidationError, match="Reload"):
        access.set_policy(actor=admin, is_enabled=False, expected_revision=1, reason="Stale form")
    access.set_policy(actor=admin, is_enabled=False, expected_revision=2, reason="Shared desk")
    assert access.policy().revision == 3 and not team_access_enabled()
    assert AuditEvent.objects.filter(action=access.POLICY_CHANGED).count() == 2
    assert not has_capability(agent, ALL_TEAMS_CAPABILITY)


def test_setting_requires_current_administrator_role_and_a_reason(
    admin, supervisor, portal_account, make_user, monkeypatch
):
    def save(actor, enabled=True, reason="Separate queues"):
        return access.set_policy(
            actor=actor, is_enabled=enabled, expected_revision=1, reason=reason
        )

    for actor in (supervisor, portal_account, make_user("owner", is_superuser=True)):
        with pytest.raises(PermissionDenied):
            save(actor)
    for reason in ("  ", "x" * (access.MAX_REASON + 1)):
        with pytest.raises(ValidationError, match="reason"):
            save(admin, reason=reason)
    for invalid in (False, 1, "on", None):
        with pytest.raises(ValidationError):
            save(admin, enabled=invalid)

    def fail(**kwargs):
        raise RuntimeError("No audit event")

    monkeypatch.setattr(access, "record_event", fail)
    with pytest.raises(RuntimeError, match="audit"):
        save(admin)
    type(admin).objects.filter(pk=admin.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        save(admin)
    assert not TeamPolicy.objects.exists()
    assert not AuditEvent.objects.filter(action=access.POLICY_CHANGED).exists()


def test_superuser_can_give_and_remove_an_expiring_all_teams_grant(client, make_user, agent):
    client.force_login(make_user("owner", is_superuser=True, is_staff=True))
    grant = Permission.objects.get(
        content_type__app_label="accounts", codename=ALL_TEAMS_CAPABILITY
    )
    last_day = grant_ends.today() + timedelta(days=10)
    _, response = change(
        client, agent, user_permissions=[grant.pk], last_day_access_all_teams=last_day.isoformat()
    )
    assert response.status_code == 302 and has_capability(agent, ALL_TEAMS_CAPABILITY)
    end = CapabilityEnd.objects.get(user=agent, permission=grant)
    assert end.ends_at == grant_ends.end_of(last_day)
    event = AuditEvent.objects.get(action="account.updated", object_id=agent.pk)
    assert event.after["permissions"] == [f"accounts.{ALL_TEAMS_CAPABILITY}"]
    assert event.after["capability_ends"] == {
        f"accounts.{ALL_TEAMS_CAPABILITY}": grant_ends.iso(end.ends_at)
    }
    _, response = change(client, agent, user_permissions=[], last_day_access_all_teams="")
    assert response.status_code == 302
    assert not has_capability(agent, ALL_TEAMS_CAPABILITY)
    assert not CapabilityEnd.objects.filter(user=agent, permission=grant).exists()
