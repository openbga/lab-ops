"""Application sign-in policy, with allauth's key verification substituted in memory.

The browser suite exercises actual WebAuthn with a virtual authenticator.
"""

import json
import logging

import pytest
from allauth.account.utils import user_pk_to_url_str
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.signals import authenticator_used
from allauth.mfa.webauthn.internal import auth
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.urls import reverse
from fido2.utils import websafe_encode

from accounts import compromised, confirmation, signin_history
from accounts.models import AccountSession, SignInEvent, SignInFactor

from .test_login import mailed_code, request_code
from .test_second_factor_enrolment import portal_account, require, session_row, sign_in
from .test_sign_in_history import events
from .test_staff_sso import DESTINATION, assert_signed_in, staff_sign_in
from .test_staff_sso import linked as linked
from .test_staff_sso import provider as provider

pytestmark = pytest.mark.django_db
Kind = SignInEvent.Kind


@pytest.fixture(autouse=True)
def key_verification(monkeypatch):
    def verify(user, response):
        if response.get("result") != "accepted":
            raise ValidationError("Example verification failure")
        auth.clear_state()
        return Authenticator.objects.get(user=user, type=Authenticator.Type.WEBAUTHN)

    monkeypatch.setattr(auth, "parse_authentication_response", lambda response: None)
    monkeypatch.setattr(auth, "complete_authentication", verify)
    monkeypatch.setattr(auth, "get_credentials", lambda user: [])
    cache.clear()
    yield
    cache.clear()


def register(user, *, passwordless=False):
    return Authenticator.objects.create(
        user=user,
        type=Authenticator.Type.WEBAUTHN,
        data={"name": "Example private key label", "passwordless": passwordless},
    )


def submit(client, url, user, *, accepted=True, **fields):
    credential = {
        "response": {"userHandle": websafe_encode(user_pk_to_url_str(user).encode())},
        "result": "accepted" if accepted else "declined",
    }
    return client.post(url, {"credential": json.dumps(credential), **fields})


def passkey(client, user, **kwargs):
    url = reverse("mfa_login_webauthn")
    options = client.get(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
    assert options["request_options"]["publicKey"]["userVerification"] == "required"
    return submit(client, url, user, **kwargs)


@pytest.mark.confirmation
@pytest.mark.parametrize("portal", [False, True])
def test_passkey_is_a_sign_in_for_this_account_but_no_confirmation(client, make_user, portal):
    user = portal_account(make_user) if portal else make_user("passkey-staff", "technical")
    user.set_unusable_password()
    user.save(update_fields=["password"])
    register(user, passwordless=True)
    require(staff=True, portal=True)
    destination = reverse("account-sign-ins")
    response = passkey(client, user, next=destination)
    assert response.url == destination
    row = session_row(client)
    assert row.user == user and row.second_factor_required and row.factor == SignInFactor.PASSKEY
    assert events(user) == [(Kind.SIGNED_IN, SignInFactor.PASSKEY, "")]
    history = client.get(destination)
    assert history.status_code == 200 and b"Passkey" in history.content
    assert b"Example private key label" not in history.content
    assert not confirmation.current(history.wsgi_request)


@pytest.mark.parametrize("email", [False, True])
def test_key_as_second_factor_records_both_steps(client, make_user, settings, email):
    user = make_user("key-factor", "technical")
    register(user)
    if email:
        settings.ACCOUNT_LOGIN_BY_CODE_ENABLED = True
        request_code(client, user.email)
        step = client.post(reverse("account_confirm_login_code"), {"code": mailed_code()})
        expected = SignInFactor.CODE_WEBAUTHN
    else:
        step = sign_in(client, user)
        expected = SignInFactor.PASSWORD_WEBAUTHN
    assert step.url == reverse("mfa_authenticate")
    assert "_auth_user_id" not in client.session
    assert submit(client, step.url, user).status_code == 302
    assert session_row(client).factor == expected
    assert events(user) == [(Kind.SIGNED_IN, expected, "")]
    assert compromised.beyond_password(expected)


@pytest.mark.usefixtures("provider")
def test_staff_sign_in_keeps_provider_checks_with_a_key(client, linked):
    register(linked.user)
    step = staff_sign_in(client)
    assert step.url == reverse("mfa_authenticate")
    assert submit(client, step.url, linked.user).url == DESTINATION
    assert_signed_in(client, linked, SignInFactor.OIDC_WEBAUTHN)
    assert compromised.beyond_password(SignInFactor.OIDC_WEBAUTHN)


def test_key_recovery_code_works_without_an_authenticator_app(client, make_user):
    user = make_user("key-recovery", "technical")
    register(user)
    code = RecoveryCodes.activate(user).get_unused_codes()[0]
    step = sign_in(client, user)
    assert client.get(step.url).context["form"].fields["code"].label == "Recovery code"
    assert client.post(step.url, {"code": code}).status_code == 302
    assert session_row(client).factor == SignInFactor.PASSWORD_RECOVERY_CODE


@pytest.mark.parametrize("accepted", [True, False], ids=["second-step-only", "rejected"])
def test_failed_standalone_key_never_identifies_an_account(client, make_user, caplog, accepted):
    user = make_user("key-anonymous", "technical")
    key = register(user, passwordless=not accepted)
    caplog.set_level(logging.INFO, logger="lab_ops.signin")
    response = passkey(client, user, accepted=accepted)
    assert response.url == reverse("account_login")
    assert "_auth_user_id" not in client.session
    assert not AccountSession.objects.exists() and not SignInEvent.objects.exists()
    assert "signin.failed user=<unknown>" in caplog.messages
    assert user.username not in caplog.text and key.data["name"] not in caplog.text
    key.refresh_from_db()
    assert key.last_used_at is None


@pytest.mark.parametrize("reauth", [False, True])
def test_key_refusal_and_lockout_are_distinct_and_attributable(client, make_user, settings, reauth):
    settings.ACCOUNT_RATE_LIMITS = {"login_failed": "1/m/key"}
    user = make_user("key-limits", "technical")
    register(user)
    if reauth:
        client.force_login(user)
        url = reverse("mfa_reauthenticate_webauthn")
        expected = Kind.REAUTHENTICATION_FAILED
    else:
        url = sign_in(client, user).url
        expected = Kind.FAILED
    submit(client, url, user, accepted=False)
    submit(client, url, user)
    attempts = SignInEvent.objects.filter(user=user).exclude(kind=Kind.SIGNED_IN).order_by("id")
    assert [(row.kind, row.factor) for row in attempts] == [
        (expected, SignInFactor.WEBAUTHN),
        (Kind.LOCKED_OUT, SignInFactor.WEBAUTHN),
    ]
    assert signin_history.event_details(attempts[0]) == "Passkey or security key not accepted"
    assert signin_history.event_details(attempts[1]) == "Refused before the key was checked"
    assert ("_auth_user_id" in client.session) == reauth


def test_passkey_still_requires_replacing_a_marked_password(client, make_user):
    user = make_user("key-change", "technical")
    register(user, passwordless=True)
    compromised.mark_compromised(
        actor=make_user("key-manager", is_staff=True, is_superuser=True),
        account_id=user.pk,
        reason="Example report",
        drawn=compromised.drawn_password(user),
    )
    passkey(client, user)
    assert session_row(client).ended_at is None
    assert client.get("/").url == reverse("account-new-password")


def test_a_key_removed_before_session_start_is_refused(client, make_user):
    user = make_user("key-removed", "technical")
    key = register(user, passwordless=True)

    def remove(**kwargs):
        Authenticator.objects.filter(pk=key.pk).delete()

    authenticator_used.connect(remove)
    try:
        assert passkey(client, user).url == reverse("account_login")
        assert "_auth_user_id" not in client.session
    finally:
        authenticator_used.disconnect(remove)
    assert not AccountSession.objects.filter(ended_at=None).exists()
    assert events(user) == [(Kind.REFUSED, SignInFactor.PASSKEY, AccountSession.Ending.KEY_REMOVED)]
    user.refresh_from_db()
    assert user.last_login is None


def test_deactivated_account_cannot_sign_in_with_a_passkey(client, make_user):
    user = make_user("key-inactive", "technical", is_active=False)
    register(user, passwordless=True)
    passkey(client, user)
    assert "_auth_user_id" not in client.session
    assert not AccountSession.objects.exists()
    assert events(user) == [(Kind.REFUSED, "", AccountSession.Ending.DEACTIVATED)]


def test_disabled_key_sign_in_is_no_longer_accepted(client, make_user, settings):
    user = make_user("key-disabled", "technical")
    register(user)
    url = sign_in(client, user).url
    assert url == reverse("mfa_authenticate")
    settings.MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]
    submit(client, url, user)
    assert "_auth_user_id" not in client.session
    assert not AccountSession.objects.exists()
    assert events(user) == [(Kind.FAILED, SignInFactor.WEBAUTHN, "")]
