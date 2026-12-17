"""Administrator-only team access setup, for the dialog and the full page."""

import pytest
from django.urls import reverse

from core.models import AuditEvent
from teams import access
from teams.models import TeamPolicy

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("which", ["supervisor", "agent", "portal_account", "owner"])
def test_team_access_setup_requires_the_admin_role(client, request, make_user, which):
    actor = (
        make_user("owner", is_staff=True, is_superuser=True)
        if which == "owner"
        else request.getfixturevalue(which)
    )
    client.force_login(actor)
    assert client.get(reverse("teams:access-overview")).status_code == 403
    edit = reverse("teams:policy-edit")
    assert client.get(edit).status_code == 403
    response = client.post(edit, {"is_enabled": "on", "reason": "Pilot", "expected_revision": 1})
    assert response.status_code == 403
    assert not TeamPolicy.objects.exists()


def test_overview_links_to_grant_management_only_for_deployment_superusers(
    client, admin, make_user
):
    url = reverse("teams:access-overview")
    client.force_login(admin)
    response = client.get(url)
    assert response.status_code == 200
    assert not response.context["policy"].is_enabled
    assert b"No changes recorded" in response.content
    assert b"Can access tickets across teams" in response.content
    assert reverse("admin:accounts_user_changelist").encode() not in response.content
    assert reverse("admin:auth_group_changelist").encode() not in response.content

    owner = make_user("owner-admin", "admin", is_staff=True, is_superuser=True)
    client.force_login(owner)
    response = client.get(url)
    assert reverse("admin:accounts_user_changelist").encode() in response.content
    assert reverse("admin:auth_group_changelist").encode() in response.content


def test_policy_form_saves_audited_changes_and_preserves_a_stale_edit(client, admin):
    client.force_login(admin)
    edit = reverse("teams:policy-edit")
    overview = reverse("teams:access-overview")
    rendered = client.get(edit, HTTP_X_VR_FORM="1")
    assert rendered.status_code == 200
    assert b"Limit staff access by team" in rendered.content
    initial = rendered.context["form"].initial
    revision = initial["expected_revision"]
    assert initial["is_enabled"] == "off"
    on = {
        "is_enabled": "on",
        "reason": "Separate receiving and testing work.",
        "expected_revision": revision,
    }
    assert client.post(edit, on).url == overview
    change = AuditEvent.objects.get(action=access.POLICY_CHANGED)
    assert change.before == {"is_enabled": False}
    assert change.after == {"is_enabled": True}
    assert change.actor == admin and change.reason == on["reason"]

    stale = client.post(edit, {**on, "is_enabled": "off", "reason": "Keep this draft."})
    assert b"Reload and review the current setting" in stale.content
    assert b"Keep this draft." in stale.content
    assert AuditEvent.objects.filter(action=access.POLICY_CHANGED).count() == 1
    assert access.policy().is_enabled

    off = {**on, "is_enabled": "off", "expected_revision": revision + 1, "reason": "Combined desk."}
    assert client.post(edit, off).url == overview
    response = client.get(overview)
    assert not response.context["policy"].is_enabled
    assert b"Last changed" in response.content
    assert b"<del" in response.content and b"changed to" in response.content
    assert b"Separate receiving and testing work." in response.content
    assert b"Combined desk." in response.content
    assert response.text.index(on["reason"]) < response.text.index(off["reason"])
    assert "Limit staff access by team" in response.text


@pytest.mark.confirmation
def test_saving_the_setting_requires_recent_confirmation(client, admin):
    client.force_login(admin)
    url = reverse("teams:policy-edit")
    data = {"is_enabled": "on", "reason": "Synthetic receiving pilot.", "expected_revision": 1}
    response = client.post(url, data)
    assert "confirm_password" in response.context["form"].errors
    assert not TeamPolicy.objects.exists()
    response = client.post(url, {**data, "confirm_password": PASSWORD})
    assert response.url == reverse("teams:access-overview")
    assert PASSWORD not in str(AuditEvent.objects.get(action=access.POLICY_CHANGED).after)
    assert "confirm_password" not in client.get(url).context["form"].fields
