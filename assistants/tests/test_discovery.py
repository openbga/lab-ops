"""OAuth discovery and public token requests use the configured lab, never the browser."""

import base64
import hashlib
import secrets
from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.contrib.auth.models import Group
from django.test import Client as Browser
from django.utils import timezone

from accounts.models import User
from assistants.models import Activity, Client, Connection, Credential, Policy

ISSUER = "https://lab.example"
RESOURCE = ISSUER + "/mcp"
PROTECTED = "/.well-known/oauth-protected-resource/mcp"
SERVER = "/.well-known/oauth-authorization-server"
TOKEN = "/oauth/token"
FORM = "application/x-www-form-urlencoded"


@pytest.fixture
def browser(db, settings):
    settings.PUBLIC_URL = ISSUER
    return Browser(enforce_csrf_checks=True)


@pytest.fixture
def enabled(browser):
    user = User.objects.create_user("reader", "reader@example.invalid")
    user.groups.add(Group.objects.get_or_create(name="client_services")[0])
    Policy.objects.create(is_enabled=True, changed_by=user, roles=["client_services"])
    return user


def test_addresses_absent_by_default_or_without_https_issuer(browser, settings):
    for path in (PROTECTED, SERVER, TOKEN, "/mcp", "/oauth/authorize"):
        response = browser.post(path, secure=True)
        assert response.status_code == 404
        assert "no-store" in response["Cache-Control"]
    assert not Policy.objects.exists()
    user = User.objects.create_user("owner", "owner@example.invalid")
    Policy.objects.create(is_enabled=True, changed_by=user)
    settings.PUBLIC_URL = "http://lab.example"
    assert browser.get(SERVER, secure=True).status_code == 404


def test_metadata_describes_only_the_supported_flow(browser, enabled):
    resource = browser.get(PROTECTED, secure=True)
    assert resource.json() == {
        "resource": RESOURCE,
        "authorization_servers": [ISSUER],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["mcp:read"],
    }
    server = browser.get(SERVER, secure=True)
    assert server.json() == {
        "issuer": ISSUER,
        "authorization_endpoint": ISSUER + "/oauth/authorize",
        "token_endpoint": ISSUER + TOKEN,
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": [
            "mcp:read",
            "mcp:add_internal_note",
            "mcp:take_ticket",
            "mcp:portal_reply",
            "mcp:log_ticket",
            "mcp:portal_raise_ticket",
        ],
        "code_challenge_methods_supported": ["S256"],
        "authorization_response_iss_parameter_supported": True,
        "client_id_metadata_document_supported": True,
    }
    for response in (resource, server):
        assert "no-store" in response["Cache-Control"]
        assert not response.cookies
    assert browser.post(SERVER, secure=True).status_code == 405
    assert browser.get(TOKEN, secure=True).status_code == 405


def test_only_a_single_utf8_form_is_accepted(browser, enabled, settings):
    settings.SECURE_SSL_REDIRECT = False
    assert browser.get(PROTECTED).status_code == 403
    assert browser.post(TOKEN).status_code == 403
    assert browser.post(TOKEN, secure=True).status_code == 415
    assert browser.post(TOKEN, secure=True, headers={"Origin": "null"}).status_code == 403
    for body in (b"code=%ff", b"code=%00", b"code=%", b"code=one&code=two", b"x=" + b"y" * 17000):
        answer = browser.post(TOKEN, body, FORM, secure=True)
        assert answer.status_code == 400
        assert answer.json() == {"error": "invalid_request"}
        assert "no-store" in answer["Cache-Control"]


@pytest.mark.parametrize(
    "actions", [[], ["add_internal_note", "take_ticket"], ["log_ticket"], ["portal_raise_ticket"]]
)
def test_code_exchange_and_refresh_are_bound_to_the_approved_request(browser, enabled, actions):
    Policy.objects.update(groups=["tickets"], actions=actions)
    granted = " ".join(["mcp:read", *(f"mcp:{action}" for action in actions)])
    mismatch = "mcp:read mcp:take_ticket"
    callback = "https://reader.example/approve?screen=lab"
    client = Client.objects.create(
        client_id="registered", name="Reader", redirect_uris=[callback], changed_by=enabled
    )
    connection = Connection.objects.create(
        user=enabled,
        client_id=client.client_id,
        client_name=client.name,
        registration=client,
        redirect_uri=callback,
        resource=RESOURCE,
        tools=["whoami", *actions],
        classes=["facts"],
        expires_at=timezone.now() + timedelta(days=1),
    )
    code, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    Credential.objects.create(
        connection=connection,
        kind=Credential.Kind.CODE,
        digest=hashlib.sha256(code.encode()).hexdigest(),
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("="),
        expires_at=timezone.now() + timedelta(minutes=1),
    )
    approval = {
        "client_id": client.client_id,
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": callback,
        "resource": RESOURCE,
    }

    def send(fields):
        reply = browser.post(TOKEN, urlencode(fields), FORM, secure=True)
        assert "no-store" in reply["Cache-Control"]
        assert not reply.cookies
        return reply.json()

    for changes, error in [
        ({"grant_type": "password"}, "unsupported_grant_type"),
        ({"scope": "more"}, "invalid_scope"),
        ({"scope": mismatch}, "invalid_scope"),
        ({"resource": "https://other.example/mcp"}, "invalid_target"),
        ({"client_secret": "unused"}, "invalid_request"),
        ({"redirect_uri": callback + "s"}, "invalid_grant"),
        ({"code_verifier": ""}, "invalid_request"),
    ]:
        assert send(approval | changes) == {"error": error}

    tokens = send(approval)
    assert tokens["scope"] == granted
    assert tokens["token_type"] == "Bearer"
    assert 0 < tokens["expires_in"] <= 900
    assert send(approval) == {"error": "invalid_grant"}
    refresh = {
        "client_id": client.client_id,
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "resource": RESOURCE,
    }
    assert send(refresh | {"scope": mismatch}) == {"error": "invalid_scope"}
    assert send(refresh | {"scope": granted + " mcp:portal_reply"}) == {"error": "invalid_scope"}
    renewed = send(refresh | {"scope": " ".join(reversed(granted.split()))})
    assert renewed["scope"] == granted
    assert tokens["access_token"] != renewed["access_token"]
    assert tokens["refresh_token"] != renewed["refresh_token"]
    assert send(refresh) == {"error": "invalid_grant"}
    connection.refresh_from_db()
    assert connection.ended_at
    history = str(list(Activity.objects.values()))
    for secret in (code, verifier, tokens["access_token"], tokens["refresh_token"]):
        assert secret not in history
