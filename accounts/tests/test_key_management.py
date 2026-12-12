"""Self-service key changes and administrative recovery. All accounts are synthetic."""

import json
from unittest.mock import Mock

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from allauth.mfa.webauthn.internal import auth
from django.contrib.admin.models import LogEntry
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.test import Client
from django.urls import resolve, reverse

from accounts import mfa_views, security_notices
from accounts.models import User
from clients.models import Client as Organization
from core.models import AuditEvent
from jobs.models import Notice

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db

KEY_NAME = "Private example key"
RESPONSE = "synthetic-registration"
NEW_NAME = "Private replacement label"


@pytest.fixture
def person(make_user):
    return make_user("key_user", "technical")


@pytest.fixture(autouse=True)
def notices(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"


@pytest.fixture
def owner(make_user):
    return make_user("key_owner", is_staff=True, is_superuser=True)


def confirmed(person):
    browser = Client()
    browser.force_login(person)
    assert (
        browser.post(reverse("account_reauthenticate"), {"password": PASSWORD}).status_code == 302
    )
    return browser


def key_for(person):
    return auth.WebAuthn.add(person, KEY_NAME, {"id": RESPONSE}).instance


def action(name, key):
    return reverse(f"mfa_{name}_webauthn", args=[key.pk])


def check_records(person, event, *, actor=None, types=("webauthn",)):
    audit = AuditEvent.objects.get(action=f"account.{event}")
    assert audit.actor == (actor or person)
    assert audit.object_id == str(person.pk)
    notice = Notice.objects.get(topic=security_notices.TOPIC, recipient=person)
    assert notice.events[0] == event
    assert notice.data["by"] == ("administrator" if actor else "self")
    assert notice.data["types"] == sorted(types)
    assert set(notice.data) == {"at", "by", "types"}
    [sent] = mail.outbox
    assert sent.to == [person.email]
    assert "passkey or security key" in sent.subject
    for private in (KEY_NAME, NEW_NAME, RESPONSE):
        assert private not in str((audit.before, audit.after, audit.reason, notice.data))
        assert private not in sent.subject + sent.body
    return audit, notice, sent


@pytest.fixture
def registration(monkeypatch):
    # Replace only the device exchange. Chromium exercises the actual ceremony.
    result = Mock()
    result.response.attestation_object.auth_data.credential_data.credential_id = b"synthetic"
    monkeypatch.setattr(auth, "parse_registration_response", lambda response: result)
    verified = Mock()
    verified.is_user_verified.return_value = True
    monkeypatch.setattr(auth, "complete_registration", lambda response: verified)
    return {"name": KEY_NAME, "credential": json.dumps({"id": RESPONSE})}


@pytest.mark.parametrize("passwordless", [True, False])
def test_first_key_issues_codes_and_one_private_notice(
    person, registration, passwordless, django_capture_on_commit_callbacks
):
    browser = confirmed(person)
    if passwordless:
        registration["passwordless"] = "on"
    with django_capture_on_commit_callbacks(execute=True):
        response = browser.post(reverse("mfa_add_webauthn"), registration)
    assert response.url == reverse("mfa_view_recovery_codes")
    key = Authenticator.objects.get(user=person, type="webauthn")
    codes = Authenticator.objects.get(user=person, type="recovery_codes")
    assert key.data["passwordless"] is passwordless
    assert key.wrap().name == KEY_NAME
    audit, notice, sent = check_records(
        person, security_notices.ADDED, types=("webauthn", "recovery_codes")
    )
    assert [a["authenticator_id"] for a in audit.after["authenticators"]] == [key.pk, codes.pk]
    assert notice.events == ["authenticator_added", "recovery_codes_replaced"]
    assert "New recovery codes were issued" in sent.body
    assert codes.data["seed"] not in str((audit.after, notice.data, sent.body))


def test_duplicate_registration_keeps_the_original_key(person, registration, monkeypatch):
    browser = confirmed(person)
    original = key_for(person)
    # The page normally starts a new ceremony when the form is rejected.
    monkeypatch.setattr(auth, "begin_registration", lambda user, passwordless: {})
    response = browser.post(reverse("mfa_add_webauthn"), registration)
    assert "This key is already on your account." in response.context["form"].non_field_errors()
    assert Authenticator.objects.get(user=person) == original
    assert not Notice.objects.exists()


def test_passkey_setup_requires_user_verification(person, registration, monkeypatch):
    binding = Mock()
    binding.is_user_verified.return_value = False
    monkeypatch.setattr(auth, "complete_registration", lambda response: binding)
    registration["passwordless"] = "on"
    response = confirmed(person).post(reverse("mfa_add_webauthn"), registration)
    assert b"The key could not be verified" in response.content
    assert not Authenticator.objects.filter(user=person).exists()
    assert not Notice.objects.exists()


def test_adding_a_key_keeps_existing_codes(
    person, registration, django_capture_on_commit_callbacks
):
    TOTP.activate(person, generate_totp_secret())
    codes = RecoveryCodes.activate(person)
    originals = codes.get_unused_codes()
    browser = confirmed(person)
    with django_capture_on_commit_callbacks(execute=True):
        response = browser.post(reverse("mfa_add_webauthn"), registration)
    assert response.url == reverse("mfa_index")
    codes.instance.refresh_from_db()
    assert codes.get_unused_codes() == originals
    audit, notice, sent = check_records(person, security_notices.ADDED)
    assert [a["type"] for a in audit.after["authenticators"]] == ["webauthn"]
    assert notice.events == ["authenticator_added"]
    assert "recovery codes" not in sent.body


def test_editing_a_portal_key_keeps_usage_and_does_not_notify_on_no_change(
    make_user, django_capture_on_commit_callbacks
):
    organization = Organization.objects.create(name="Synthetic practice")
    portal = make_user("portal_key", client=organization)
    key = key_for(portal)
    browser = confirmed(portal)
    url = action("edit", key)
    assert browser.get(url).status_code == 200
    key.record_usage()
    assert browser.post(url, {"name": " "}).context["form"].errors
    assert browser.post(url, {"name": KEY_NAME}).url == reverse("mfa_list_webauthn")
    assert not Notice.objects.exists()
    with django_capture_on_commit_callbacks(execute=True):
        response = browser.post(url, {"name": NEW_NAME})
    assert response.url == reverse("mfa_list_webauthn")
    saved = Authenticator.objects.get(pk=key.pk)
    assert saved.last_used_at == key.last_used_at
    assert saved.data == {**key.data, "name": NEW_NAME}
    audit, _, sent = check_records(portal, security_notices.RENAMED)
    assert audit.after["authenticators"][0]["authenticator_id"] == key.pk
    assert "renamed" in sent.body


@pytest.mark.parametrize("other", ["app", "key", None])
def test_only_the_last_key_or_app_takes_codes_with_it(
    person, other, django_capture_on_commit_callbacks
):
    key = key_for(person)
    if other == "app":
        TOTP.activate(person, generate_totp_secret())
    elif other == "key":
        key_for(person)
    codes = RecoveryCodes.activate(person).instance
    browser = confirmed(person)
    with django_capture_on_commit_callbacks(execute=True):
        response = browser.post(action("remove", key))
    assert response.url == reverse("mfa_list_webauthn")
    assert not Authenticator.objects.filter(pk=key.pk).exists()
    assert Authenticator.objects.filter(pk=codes.pk).exists() is bool(other)
    types = ["webauthn"] if other else ["webauthn", "recovery_codes"]
    audit, _, sent = check_records(person, security_notices.REMOVED, types=types)
    assert [a["type"] for a in audit.before["authenticators"]] == types
    assert ("recovery codes" in sent.body) is (other is None)


def test_removing_app_keeps_key_and_recovery_codes(person):
    key = key_for(person)
    TOTP.activate(person, generate_totp_secret())
    codes = RecoveryCodes.activate(person).instance
    assert confirmed(person).post(reverse("mfa_deactivate_totp")).url == reverse("mfa_index")
    assert set(Authenticator.objects.filter(user=person).values_list("pk", flat=True)) == {
        key.pk,
        codes.pk,
    }
    assert Notice.objects.get().data["types"] == ["totp"]


def test_admin_removes_only_the_lost_key_and_does_not_see_its_name(
    person, owner, client, django_capture_on_commit_callbacks
):
    key = key_for(person)
    codes = RecoveryCodes.activate(person).instance
    client.force_login(owner)
    for view in ("change", "history", "delete"):
        url = reverse(f"admin:mfa_authenticator_{view}", args=[key.pk])
        page = client.get(url)
        assert page.status_code == 200
        assert KEY_NAME.encode() not in page.content and RESPONSE.encode() not in page.content
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(url, {"post": "yes"})
    assert response.status_code == 302
    assert not Authenticator.objects.filter(pk=key.pk).exists()
    assert Authenticator.objects.filter(pk=codes.pk).exists()
    assert not LogEntry.objects.filter(object_repr__contains=KEY_NAME).exists()
    audit, _, sent = check_records(person, security_notices.REMOVED, actor=owner)
    assert audit.before["authenticator_id"] == key.pk
    assert "An administrator removed a passkey or security key" in sent.body


@pytest.mark.parametrize("operation", ["edit", "remove"])
def test_a_key_must_still_belong_to_the_signed_in_account(person, owner, operation):
    browser = confirmed(person)
    other_key = key_for(owner)
    for key in [other_key, TOTP.activate(person, generate_totp_secret()).instance]:
        url = action(operation, key)
        assert browser.get(url).status_code == 404
        assert browser.post(url, {"name": NEW_NAME}).url == reverse("mfa_list_webauthn")
        assert Authenticator.objects.get(pk=key.pk).data == key.data
    key = key_for(person)
    url = action(operation, key)
    assert browser.get(url).status_code == 200
    key.delete()
    assert browser.post(url, {"name": NEW_NAME}).url == reverse("mfa_list_webauthn")
    assert not Authenticator.objects.filter(user=person, type="webauthn").exists()
    assert not Notice.objects.exists()


def test_routes_require_reauthentication_and_reject_locked_accounts(person, client, owner):
    key = key_for(person)
    routes = {
        reverse("mfa_add_webauthn"): mfa_views.add_webauthn,
        action("edit", key): mfa_views.edit_webauthn,
        action("remove", key): mfa_views.remove_webauthn,
    }
    client.force_login(person)
    for url, handler in routes.items():
        assert resolve(url).func is handler
        assert "reauthenticate" in client.post(url, {"name": NEW_NAME}).url
    User.objects.filter(pk=person.pk).update(credentials_locked=True)
    for url in routes:
        assert client.post(url, {"name": NEW_NAME}).url == reverse("dashboard")
    client.force_login(owner)
    url = reverse("admin:mfa_authenticator_delete", args=[key.pk])
    assert client.post(url, {"post": "yes"}).status_code == 403
    assert Authenticator.objects.get(pk=key.pk).data == key.data
    assert not Notice.objects.exists()


@pytest.mark.parametrize("changed", [{"is_active": False}, {"credentials_locked": True}])
def test_check_account_again_under_the_lock(person, changed, rf):
    request = rf.post(reverse("mfa_add_webauthn"))
    request.user = person
    User.objects.filter(pk=person.pk).update(**changed)
    with transaction.atomic(), pytest.raises(PermissionDenied):
        mfa_views._lock_account(request)


def test_malformed_response_does_not_add_a_key(person):
    browser = confirmed(person)
    url = reverse("mfa_add_webauthn")
    for credential in ("{}", "false", "not a registration"):
        response = browser.post(url, {"name": KEY_NAME, "credential": credential})
        assert response.status_code == 200
        assert response.context["form"].errors
        assert response.context["form"]["name"].value() == KEY_NAME
    assert not Authenticator.objects.filter(user=person).exists()
    assert not Notice.objects.exists()


def test_audit_failure_rolls_back_removal_and_notice(person, monkeypatch):
    key = key_for(person)
    codes = RecoveryCodes.activate(person).instance
    browser = confirmed(person)
    monkeypatch.setattr(mfa_views, "record_event", Mock(side_effect=RuntimeError("audit failed")))
    with pytest.raises(RuntimeError, match="audit failed"):
        browser.post(action("remove", key))
    assert Authenticator.objects.filter(pk__in=[key.pk, codes.pk]).count() == 2
    assert not Notice.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_administrator_and_account_holder_removing_the_same_key(person, owner, settings):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import connections

    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    key = key_for(person)
    codes = RecoveryCodes.activate(person).instance
    admin = Client()
    admin.force_login(owner)
    browser = confirmed(person)
    start = Barrier(2)

    def submit(client, route, data):
        try:
            start.wait(timeout=10)
            return client.post(route, data).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        admin_url = reverse("admin:mfa_authenticator_delete", args=[key.pk])
        lost = workers.submit(submit, admin, admin_url, {"post": "yes"})
        self_service = workers.submit(submit, browser, action("remove", key), {})
        assert lost.result(timeout=15) == self_service.result(timeout=15) == 302

    assert not Authenticator.objects.filter(pk=key.pk).exists()
    audit = AuditEvent.objects.get(action="account.authenticator_removed")
    notice = Notice.objects.get(topic=security_notices.TOPIC, recipient=person)
    by_admin = audit.actor_id == owner.pk
    assert notice.data["by"] == ("administrator" if by_admin else "self")
    assert Authenticator.objects.filter(pk=codes.pk).exists() == by_admin
    assert notice.data["types"] == (["webauthn"] if by_admin else ["recovery_codes", "webauthn"])
