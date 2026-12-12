"""An external system can be named in history but cannot be used for human work."""

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.test import RequestFactory
from django.urls import reverse

from accounts.adapter import ClosedSignupAdapter
from accounts.directory import human_accounts
from accounts.models import User
from inbound.services import connect
from jobs.actor import is_system_account, system_accounts
from links.models import ExternalSystem
from links.services import update_system
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db


@pytest.fixture
def integration():
    owner = User.objects.create_user(
        "example-owner", "owner@example.invalid", is_staff=True, is_superuser=True
    )
    owner.groups.add(Group.objects.get_or_create(name="admin")[0])
    system = ExternalSystem.objects.create(key="example-connect", name="Example orders")
    return owner, connect(actor=owner, system_id=system.pk)


def test_a_machine_is_visible_for_attribution_but_never_a_person(integration, mailoutbox):
    owner, connection = integration
    user = connection.account
    assert is_system_account(user) and not is_system_account(owner)
    assert system_accounts()[user.pk] == connection.system.name
    assert set(human_accounts(User.objects.filter(pk__in=(owner.pk, user.pk)))) == {owner}
    request = RequestFactory().get("/")
    request.user = owner
    console = admin.site._registry[User]
    assert console.has_view_permission(request, user)
    assert not console.has_change_permission(request, user)
    ClosedSignupAdapter().send_password_reset_mail(user, user.email, {})
    assert not mailoutbox


@pytest.mark.parametrize(
    "changes",
    [{"is_active": True}, {"is_staff": True}, {"is_superuser": True}, {"password": "usable"}],
)
def test_account_state_cannot_give_a_machine_human_access(integration, changes):
    _, connection = integration
    with pytest.raises(IntegrityError, match="machine_identity_has_no_login"), transaction.atomic():
        User.objects.filter(pk=connection.account_id).update(**changes)


def test_only_a_global_administrator_can_change_a_connected_system(integration, client):
    owner, connection = integration
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(owner)
    url = reverse("links:system-edit", args=[connection.system_id])
    detail = reverse("inbound_admin:index")
    listing = reverse("links:system-list")
    restricted = client.get(listing)
    assert not restricted.context["manage_inbound"]
    assert f'href="{detail}"' not in restricted.text
    assert f'href="{url}"' not in restricted.text
    assert client.get(url).status_code == 403
    save = dict(
        actor=owner,
        system_id=connection.system_id,
        expected_revision=1,
        reason="Change the integration name",
        name="Example orders two",
    )
    with pytest.raises(PermissionDenied):
        update_system(**save)
    RegionGrant.objects.create(user=owner, region=None, granted_by=owner)
    permitted = client.get(listing)
    assert permitted.context["manage_inbound"]
    assert f'href="{detail}"' in permitted.text
    assert f'href="{url}"' in permitted.text
    assert client.get(url).status_code == 200
    assert update_system(**save).name == save["name"]
