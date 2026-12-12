"""Second-factor setup and confirmation after allauth checks a synthetic key.

The browser journey covers the key prompt. These checks start at allauth's successful
authentication step, including its real session records and authenticator usage.
"""

from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from allauth.core.context import request_context
from allauth.mfa.base.internal.flows import post_authentication
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.webauthn.internal.flows import reauthenticate
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import RequestFactory
from django.urls import reverse
from django.views.debug import SafeExceptionReporterFilter

from accounts import confirmation, enrolment
from core import second_factor, signing
from core.lab_profile_forms import ConfirmBeforeRevealForm
from core.models import RevealConfirmationRule, SigningPolicy

from .conftest import PASSWORD
from .test_confirm_identity import code_for, request_for, with_authenticator
from .test_second_factor_enrolment import portal_account, require

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]


@pytest.fixture(autouse=True)
def fresh_limits():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def actor(make_user):
    return make_user("key_reviewer", "admin", is_staff=True, is_superuser=True)


def add_key(user):
    return Authenticator.objects.create(
        user=user, type=Authenticator.Type.WEBAUTHN, data={"name": "Test key"}
    )


def confirm_key(client, key):
    request = request_for(client, key.user)
    with request_context(request):
        reauthenticate(request, key)
    request.session.save()
    return request


@pytest.mark.parametrize("portal", [False, True])
def test_adding_a_key_satisfies_required_setup_and_preserves_destination(client, make_user, portal):
    user = portal_account(make_user) if portal else make_user("key_setup", "technical")
    rule = require(staff=True, portal=True)
    client.force_login(user)
    setup = reverse(enrolment.ENROLMENT_ROUTE)
    destination = reverse("account-sign-ins") + "?page=1"
    assert client.get(destination).url == setup
    assert second_factor.counts(rule) == (1, 1)
    add = reverse("mfa_add_webauthn")
    assert add in client.get(setup).text
    assert client.get(add).url.startswith(reverse("account_reauthenticate"))
    assert client.session[enrolment.NEXT_KEY] == destination
    add_key(user)
    assert second_factor.counts(rule) == (1, 0)
    assert client.get(setup).url == destination
    assert enrolment.NEXT_KEY not in client.session


@pytest.mark.parametrize("password", [False, True])
@pytest.mark.parametrize("backup", [False, True])
def test_confirm_a_change_in_another_tab_with_a_key(client, actor, password, backup):
    if not password:
        actor.set_unusable_password()
        actor.save(update_fields=["password"])
    key = add_key(actor)
    if backup:
        RecoveryCodes.activate(actor)
    client.force_login(actor)
    url = reverse("admin:auth_group_add")
    page = (
        client.get(url).text.split('id="confirm-identity-heading"', 1)[1].split("</fieldset>", 1)[0]
    )
    target = urlencode({"next": reverse("mfa_index") + "?confirmed=1"})
    assert f'href="{reverse("mfa_reauthenticate_webauthn")}?{target}" target="_blank"' in page
    assert ('name="confirm_password"' in page) is password
    assert ('name="confirm_code"' in page) is backup
    assert "authenticator app" not in page
    data = {"name": "Synthetic shift"}
    if password:
        data["confirm_password"] = PASSWORD
    refused = client.post(url, data)
    assert refused.status_code == 200
    assert "Use your passkey or security key" in refused.text
    assert 'value="Synthetic shift"' in refused.text
    assert not Group.objects.filter(name=data["name"]).exists()
    request = confirm_key(client, key)
    assert confirmation.current(request) is (not password)
    if password:
        assert "Incorrect password." in client.post(url, {**data, "confirm_password": "wrong"}).text
    assert client.post(url, data).status_code == 302
    assert Group.objects.filter(name=data["name"]).exists()
    assert confirmation.current(request_for(client, actor))


@pytest.mark.parametrize("passwordless", [False, True])
def test_a_key_used_for_sign_in_does_not_confirm_a_change(client, actor, passwordless):
    actor.set_unusable_password()
    actor.save(update_fields=["password"])
    key = add_key(actor)
    client.force_login(actor)
    request = request_for(client, actor)
    post_authentication(request, key, passwordless=passwordless)
    assert not confirmation.current(request)


def test_proof_expires_and_only_counts_for_the_current_key(client, actor, monkeypatch):
    actor.set_unusable_password()
    actor.save(update_fields=["password"])
    spare = add_key(actor)
    key = add_key(actor)
    client.force_login(actor)
    request = confirm_key(client, key)
    assert confirmation.current(request)
    with monkeypatch.context() as patch:
        late = confirmation.time.time() + confirmation.window()
        patch.setattr(confirmation, "time", SimpleNamespace(time=lambda: late))
        assert not confirmation.current(request)
    key.delete()
    assert not confirmation.current(request)
    request = confirm_key(client, spare)
    assert confirmation.current(request)
    add_key(actor)
    assert not confirmation.current(request)


def test_replacing_the_key_during_confirmation_refuses_the_form(client, actor):
    key = add_key(actor)
    client.force_login(actor)
    request = confirm_key(client, key)
    with request_context(request):
        form = ConfirmBeforeRevealForm({"confirm_password": PASSWORD})
        key.delete()
        add_key(actor)
        assert not form.is_valid()
        assert confirmation.AGAIN in form.non_field_errors()
        assert not confirmation.current(request)


@pytest.mark.parametrize("app", [False, True])
def test_code_still_confirms_first_reveal_with_a_key_enrolled(client, actor, app):
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True)
    add_key(actor)
    secret = with_authenticator(actor) if app else None
    codes = RecoveryCodes.activate(actor)
    unused = codes.get_unused_codes()
    client.force_login(actor)
    url = reverse("account-confirm-reveal")
    page = client.get(url)
    assert "Use a passkey or security key" in page.text
    expected = "Authenticator or recovery code" if app else "Recovery code"
    assert page.context["form"]["confirm_code"].label == expected
    code = code_for(secret) if app else unused[0]
    response = client.post(url, {"confirm_password": PASSWORD, "confirm_code": code})
    assert response.status_code == 302
    assert client.session["_reveal_confirmed"][0] == actor.pk
    codes.instance.refresh_from_db()
    assert codes.get_unused_codes() == (unused if app else unused[1:])


def test_key_confirmation_does_not_replace_a_required_signing_code(client, actor):
    policy = SigningPolicy.objects.create(pk=1, require_totp=True)
    key = add_key(actor)
    client.force_login(actor)
    request = confirm_key(client, key)
    with request_context(request):
        proof, error = signing.check_factors(
            request,
            kind="document_approval",
            revision=policy.revision,
            username=actor.username,
            password=PASSWORD,
            code="",
        )
    assert proof is None
    assert error == ("confirm_code", signing.NO_APP)


def test_error_reports_omit_the_posted_credential(settings):
    settings.DEBUG = False
    request = RequestFactory().post("/", {"credential": "synthetic"})
    confirmation.mark_sensitive(request)
    reporter = SafeExceptionReporterFilter()
    assert reporter.get_post_parameters(request)["credential"] == reporter.cleansed_substitute
