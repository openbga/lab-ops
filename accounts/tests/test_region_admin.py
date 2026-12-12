"""Organization scope follows portal accounts in administration. Synthetic accounts only."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.db import connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts import compromised, deactivation, directory, session_list
from accounts.models import User
from clients.models import Client
from locations.models import Region, RegionCountry
from region_access.models import RegionGrant, RegionPolicy

from .test_admin import add_user
from .test_confirm_identity import account_change, page_data

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(make_user, client):
    owner = make_user("owner", "admin", is_staff=True, is_superuser=True)
    region = Region.objects.create(name="Northern")
    RegionCountry.objects.create(region=region, country="CA")
    RegionGrant.objects.create(user=owner, region=region, granted_by=owner)
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(owner)
    return owner


@pytest.fixture
def portal(make_user):
    organization = Client.objects.create(name="Synthetic northern clinic", country="CA")
    return make_user("northclient", client=organization)


def admin_url(name, *args):
    return reverse(f"admin:{name}", args=args)


def test_user_editor_picker_filters_and_submitted_identifiers(client, owner, portal):
    hidden = Client.objects.create(name="Outside clinic", country="US")
    visible = Client.objects.create(name="New clinic", country="CA")
    for url in (
        admin_url("accounts_user_changelist"),
        admin_url("accounts_user_add"),
        admin_url("accounts_user_change", portal.pk),
    ):
        page = client.get(url)
        assert page.status_code == 200
        assert (
            portal.client.name.encode() in page.content and hidden.name.encode() not in page.content
        )
    add = admin_url("accounts_user_add")
    assert client.get(add, {"client": hidden.pk}).status_code == 404
    assert client.get(add, {"client": visible.pk}).status_code == 200
    assert "client" in add_user(client, client=hidden.pk).context["adminform"].form.errors
    assert not User.objects.filter(username="newuser").exists()
    refused = account_change(client, portal, client=hidden.pk, first_name="Edited")
    assert "client" in refused.context["adminform"].form.errors
    assert b"Edited" in refused.content and hidden.name.encode() not in refused.content
    portal.refresh_from_db()
    assert portal.client.country == "CA" and not portal.first_name
    assert account_change(client, portal, client=visible.pk).status_code == 302
    portal.refresh_from_db()
    assert portal.client == visible
    assert add_user(client, client=visible.pk).status_code == 302


def test_only_human_accounts_are_offered_for_staff_work(client, owner, make_user):
    from jobs.actor import system_account
    from routing.actor import system_account as rules_account

    automated = (system_account(), rules_account())
    human = make_user("humanstaff", "technical")
    for account in automated:
        User.objects.filter(pk=account.pk).update(is_active=True)
        account.groups.set(human.groups.all())

    for name in ("staff", "role-holders"):
        url = reverse("lookup", args=[name])
        assert client.get(url, {"q": human.username}).json()["results"]
        for account in automated:
            assert client.get(url, {"q": account.username}).json()["results"] == []

    page = client.get(admin_url("accounts_user_changelist"), {"account_type": "staff"})
    people = {account.pk for account in page.context["cl"].result_list}
    assert human.pk in people
    assert all(account.pk not in people for account in automated)


def test_grant_expires_while_portal_user_page_is_open(client, owner, portal, make_user):
    staff = make_user("staffmember", "technical")
    email = EmailAddress.objects.create(user=portal, email=portal.email)
    factor = Authenticator.objects.create(user=portal, type="totp", data={})
    change = admin_url("accounts_user_change", portal.pk)
    assert account_change(client, portal, first_name="Before").status_code == 302
    page = client.get(change)
    posted = page_data(page.context["adminform"].form, first_name="After")
    assert portal.username.encode() in client.get(admin_url("index")).content
    RegionGrant.objects.filter(user=owner).update(ends_at=timezone.now() - timedelta(days=1))
    for route in (
        "index",
        "accounts_user_changelist",
        "mfa_authenticator_changelist",
        "account_emailaddress_changelist",
    ):
        body = client.get(admin_url(route)).content
        assert portal.username.encode() not in body and portal.client.name.encode() not in body
    for route, pk in (
        ("accounts_user_change", portal.pk),
        ("accounts_user_history", portal.pk),
        ("account_emailaddress_change", email.pk),
        ("account_emailaddress_history", email.pk),
        ("mfa_authenticator_change", factor.pk),
        ("mfa_authenticator_delete", factor.pk),
    ):
        assert client.get(admin_url(route, pk)).status_code == 302
    for route in (
        "accounts_user_deactivate",
        "accounts_user_compromised",
        "accounts_user_sessions",
        "auth_user_password_change",
    ):
        assert client.get(admin_url(route, portal.pk)).status_code == 404
    assert client.post(change, posted).status_code == 302
    portal.refresh_from_db()
    assert portal.first_name == "Before"
    assert client.get(admin_url("accounts_user_change", staff.pk)).status_code == 200
    assert (
        client.post(admin_url("mfa_authenticator_delete", factor.pk), {"post": "yes"}).status_code
        == 302
    )
    assert Authenticator.objects.filter(pk=factor.pk).exists()
    with pytest.raises(User.DoesNotExist):
        deactivation.deactivate(actor=owner, account_id=portal.pk, reason="Closed", drawn="")
    with pytest.raises(User.DoesNotExist):
        compromised.mark_compromised(actor=owner, account_id=portal.pk, reason="Lost", drawn="")
    with pytest.raises(User.DoesNotExist):
        session_list.end_account_sessions(actor=owner, account_id=portal.pk, reason="Lost")


def test_owner_without_an_operational_role_retains_staff_management(client, owner, portal):
    owner.groups.clear()
    change = admin_url("accounts_user_change", portal.pk)
    assert client.get(change).status_code == 302
    assert client.get(admin_url("accounts_user_change", owner.pk)).status_code == 200
    assert client.get(admin_url("auth_group_changelist")).status_code == 200
    RegionPolicy.objects.update(is_enabled=False)
    assert client.get(change).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_a_client_leaves_scope_while_a_confirmed_edit_waits_for_it(
    client, owner, portal, monkeypatch
):
    url = admin_url("accounts_user_change", portal.pk)
    sent = page_data(client.get(url).context["adminform"].form, first_name="After")
    reached_client = Event()
    lock = directory.locked_client

    def signal(owner, pk):
        reached_client.set()
        return lock(owner, pk)

    def save():
        try:
            return client.post(url, sent).status_code
        finally:
            connections.close_all()

    monkeypatch.setattr(directory, "locked_client", signal)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            Client.objects.filter(pk=portal.client_id).update(country="US")
            result = executor.submit(save)
            assert reached_client.wait(timeout=10)
        assert result.result(timeout=10) == 404
    portal.refresh_from_db()
    assert portal.first_name == ""
