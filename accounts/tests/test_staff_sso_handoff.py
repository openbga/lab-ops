"""Lifecycle of a local, anonymous handoff to the laboratory's configured provider."""

import json
from unittest.mock import Mock

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from accounts import oidc, staff_sso_views
from accounts.models import AccountSession, User

pytestmark = pytest.mark.django_db
ISSUER = "https://identity.example.invalid"
START = ISSUER + "/authorize"


@pytest.fixture
def configured(settings, monkeypatch):
    cache.clear()
    settings.PUBLIC_URL = "https://office.example.invalid"
    settings.STAFF_OIDC_ISSUER = ISSUER
    settings.STAFF_OIDC_CLIENT_ID = "example-application"
    settings.STAFF_OIDC_CLIENT_SECRET = "synthetic-local-value"
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = False
    monkeypatch.setattr(oidc, "authorize", Mock(return_value=START))
    monkeypatch.setattr(oidc, "identify", Mock(side_effect=oidc.Unavailable))
    yield
    cache.clear()


def _start(client, **data):
    response = client.post(reverse("staff_sso_begin"), data)
    assert response.status_code == 302 and response.url == START
    return oidc.authorize.call_args.kwargs


def _return(client, **params):
    response = client.get(reverse("staff_sso_callback"), params)
    assert response.url == reverse("account_login")
    assert response["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response["Cache-Control"]


def test_staff_option_requires_a_complete_provider(client, configured, settings):
    route = reverse("staff_sso_begin")
    enabled = client.get(reverse("account_login")).content.decode()
    assert f'action="{route}"' in enabled and ">Staff single sign-on</button>" in enabled
    settings.STAFF_OIDC_CLIENT_SECRET = ""
    page = client.get(reverse("account_login")).content.decode()
    assert f'action="{route}"' not in page
    assert 'name="password"' in page
    response = client.post(reverse("staff_sso_begin"))
    assert response.url == reverse("account_login")
    oidc.authorize.assert_not_called()


def test_entrance_uses_a_local_post_then_a_fresh_navigation(configured):
    client = Client(enforce_csrf_checks=True)
    route = reverse("staff_sso_begin")
    assert client.get(route).status_code == 405
    assert client.post(route).status_code == 403
    page = client.get(reverse("account_login"), {"next": "/requests/"})
    assert route in page.content.decode()
    response = client.post(
        route,
        {"csrfmiddlewaretoken": client.cookies["csrftoken"].value, "next": "/requests/"},
        headers={"Accept": "text/html"},
    )
    assert response.status_code == 200
    assert response["Refresh"] == f"0; url={START}"
    assert "form-action 'self'" in response["Content-Security-Policy"]
    assert response["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response["Cache-Control"]
    assert f'href="{START}"' in response.content.decode()
    assert client.session[staff_sso_views.PENDING]["next"] == "/requests/"


def test_provider_failure_returns_to_local_options(client, configured, settings, caplog):
    proof = _start(client, next="https://unrelated.example.invalid/")
    pending = client.session[staff_sso_views.PENDING]
    assert pending["next"] == settings.LOGIN_REDIRECT_URL
    saved = json.dumps(pending)
    for value in (*proof.values(), settings.STAFF_OIDC_CLIENT_SECRET):
        assert value not in saved
    _return(client, state=proof["state"], code="synthetic-callback", iss=ISSUER)
    oidc.identify.assert_called_once_with(
        oidc.provider(), code="synthetic-callback", nonce=proof["nonce"], verifier=proof["verifier"]
    )
    assert staff_sso_views.PENDING not in client.session
    assert "synthetic-callback" not in caplog.text
    assert not AccountSession.objects.exists()
    assert not User.objects.exists()
    _return(client, state=proof["state"], code="synthetic-callback")
    assert oidc.identify.call_count == 1


def test_discovery_failure_has_one_public_message(client, configured):
    oidc.authorize.side_effect = oidc.Unavailable
    response = client.post(reverse("staff_sso_begin"), follow=True)
    assert response.redirect_chain == [(reverse("account_login"), 302)]
    assert b"Staff single sign-on did not finish." in response.content
    assert staff_sso_views.PENDING not in client.session


def test_attempts_are_bound_to_the_original_browser_and_expire(client, configured, monkeypatch):
    clock = Mock(return_value=1700000000)
    monkeypatch.setattr(staff_sso_views, "time", clock)
    first = _start(client)
    second = _start(client)
    for key in ("state", "verifier", "nonce"):
        assert first[key] != second[key]
    _return(client, state=first["state"], code="unused")
    _return(Client(), state=second["state"], code="unused")
    assert staff_sso_views.PENDING in client.session
    clock.return_value += staff_sso_views.LIFETIME
    _return(client, state=second["state"], code="unused")
    assert staff_sso_views.PENDING not in client.session
    oidc.identify.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"STAFF_OIDC_CLIENT_ID": "replacement"},
        {"STAFF_OIDC_TRUST_SECOND_FACTOR": True},
        {"STAFF_OIDC_ISSUER": "https://new.example.invalid"},
        {"STAFF_OIDC_CLIENT_SECRET": ""},
        {"PUBLIC_URL": "https://another.example.invalid"},
    ],
)
def test_changed_configuration_needs_a_new_start(client, configured, settings, change):
    proof = _start(client)
    for key, value in change.items():
        setattr(settings, key, value)
    _return(client, state=proof["state"], code="unused")
    assert staff_sso_views.PENDING not in client.session
    oidc.identify.assert_not_called()


@pytest.mark.parametrize(
    "params",
    [
        {"error": "access_denied"},
        {"code": ""},
        {"code": ["first", "second"]},
        {"code": "unused", "iss": "https://different.example.invalid"},
    ],
)
def test_an_incomplete_response_returns_to_sign_in(client, configured, params):
    proof = _start(client)
    _return(client, state=proof["state"], **params)
    assert staff_sso_views.PENDING not in client.session
    oidc.identify.assert_not_called()
