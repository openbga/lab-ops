"""Streamable HTTP requests from a synthetic client, without a session or a network."""

import hashlib
import json
import secrets
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.test import Client as Browser
from django.utils import timezone

from accounts.models import User
from assistants.models import Activity, Client, Connection, Credential, Policy

ISSUER = "https://lab.example"
CURRENT = "2026-07-28"
VERSION = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
ACCEPT = "application/json, text/event-stream"


@pytest.fixture
def reader(db, settings):
    settings.PUBLIC_URL = ISSUER
    settings.SECURE_SSL_REDIRECT = False
    owner = User.objects.create_user("owner", "owner@example.invalid", first_name="Ada")
    owner.groups.add(Group.objects.get_or_create(name="client_services")[0])
    Policy.objects.create(is_enabled=True, roles=["client_services"], changed_by=owner)
    client = Client.objects.create(
        client_id="reader",
        name="Example reader",
        redirect_uris=["https://reader.example/approve"],
        changed_by=owner,
    )
    connection = Connection.objects.create(
        user=owner,
        client_id=client.client_id,
        client_name=client.name,
        registration=client,
        redirect_uri=client.redirect_uris[0],
        resource=ISSUER + "/mcp",
        tools=["whoami"],
        classes=["facts"],
        expires_at=timezone.now() + timedelta(days=1),
    )
    token = secrets.token_urlsafe(32)
    Credential.objects.create(
        connection=connection,
        digest=hashlib.sha256(token.encode()).hexdigest(),
        kind=Credential.Kind.ACCESS,
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    return Browser(
        enforce_csrf_checks=True, headers={"Accept": ACCEPT, "Authorization": f"Bearer {token}"}
    )


def _send(reader, message, headers=None, *, secure=True, content_type="application/json"):
    reply = reader.post("/mcp", message, content_type, secure=secure, headers=headers)
    assert "no-store" in reply["Cache-Control"]
    assert not reply.cookies and "Mcp-Session-Id" not in reply
    return reply


def _modern(reader, method, *, params=None, headers=None, version=CURRENT):
    body = {
        "jsonrpc": "2.0",
        "id": "a",
        "method": method,
        "params": {"_meta": {VERSION: version, CAPABILITIES: {}}} | (params or {}),
    }
    mirrors = {"MCP-Protocol-Version": version, "Mcp-Method": method}
    return _send(reader, body, mirrors | (headers or {}))


def test_requires_https_and_bearer_even_with_a_signed_in_browser(reader):
    other = User.objects.create_user("other", "other@example.invalid")
    browser = Browser(enforce_csrf_checks=True)
    browser.force_login(other)
    denied = _send(browser, {})
    assert denied.status_code == 401
    assert denied["WWW-Authenticate"] == (
        f'Bearer resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp", '
        'scope="mcp:read"'
    )
    assert Activity.objects.get().account is None
    assert _send(reader, {}, {"Origin": ISSUER + ".invalid"}).status_code == 403
    assert _send(reader, {}, secure=False).status_code == 403
    assert _send(reader, {}, {"Authorization": "Bearer incorrect"}).status_code == 401
    for method in (reader.get, reader.delete):
        assert method("/mcp", secure=True).status_code == 405
    assert Activity.objects.filter(outcome=Activity.Outcome.DENIED).count() == 4


def test_direct_tool_calls_and_content_free_history(reader, caplog):
    answer = _modern(
        reader,
        "tools/call",
        params={"name": "whoami"},
        headers={"Mcp-Name": "=?base64?d2hvYW1p?=", "Origin": ISSUER},
    )
    assert answer.status_code == 200
    result = answer.json()["result"]
    assert result["resultType"] == "complete"
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    event = Activity.objects.get()
    assert event.action == Activity.Action.CALL and event.operation == "whoami"
    assert event.request_ref == answer["X-Request-ID"]
    assert event.account == event.connection.user and event.client_name == "Example reader"
    assert event.classes == ["facts"] and event.outcome == Activity.Outcome.ALLOWED

    marker = "private-untrusted-input"
    invalid = _modern(
        reader,
        "tools/call",
        params={"name": "whoami", "arguments": {"field": marker}},
        headers={"Mcp-Name": "whoami"},
    )
    assert invalid.json()["result"]["isError"] is True
    assert marker not in invalid.content.decode()
    unknown = _modern(reader, "tools/call", params={"name": marker}, headers={"Mcp-Name": marker})
    assert unknown.json()["error"]["code"] == -32602
    assert _modern(reader, marker).status_code == 404
    assert marker not in caplog.text + str(list(Activity.objects.values()))
    assert Activity.objects.count() == 4


def test_modern_discovery_and_catalog_are_private(reader):
    discover = _modern(reader, "server/discover").json()
    catalog = _modern(reader, "tools/list").json()
    for reply in (discover, catalog):
        assert reply["id"] == "a" and reply["jsonrpc"] == "2.0"
        result = reply["result"]
        assert result["resultType"] == "complete"
        assert result["ttlMs"] == 0 and result["cacheScope"] == "private"
        assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"]
    assert CURRENT in discover["result"]["supportedVersions"]
    assert discover["result"]["capabilities"] == {"tools": {}}
    assert [tool["name"] for tool in catalog["result"]["tools"]] == ["whoami"]
    ping = _modern(reader, "ping")
    assert ping.status_code == 404 and ping.json()["error"]["code"] == -32601


def test_metadata_and_header_errors(reader):
    body = {"jsonrpc": "2.0", "id": 0, "method": "tools/list"}
    assert _send(reader, body, {"Mcp-Method": "tools/list"}).json()["error"]["code"] == -32602
    body["params"] = {"_meta": {VERSION: CURRENT, CAPABILITIES: {}}}
    for headers in ({"Mcp-Method": "tools/list"}, {"MCP-Protocol-Version": CURRENT}):
        assert _send(reader, body, headers).json()["error"]["code"] == -32020
    for meta in ({}, {VERSION: CURRENT}, {CAPABILITIES: {}}, {VERSION: CURRENT, CAPABILITIES: []}):
        reply = _modern(reader, "tools/list", params={"_meta": meta})
        assert reply.status_code == 400 and reply.json()["error"]["code"] == -32602
    for headers in [
        {},
        {"Mcp-Name": "WHOAMI"},
        {"Mcp-Name": "=?base64?*?="},
        {"Mcp-Name": "whoami", "Mcp-Method": "Tools/call"},
        {"Mcp-Name": "whoami", "MCP-Protocol-Version": "2025-11-25"},
    ]:
        reply = _modern(reader, "tools/call", params={"name": "whoami"}, headers=headers)
        assert reply.status_code == 400 and reply.json()["error"]["code"] == -32020
    future = _modern(reader, "tools/list", version="2030-03-03")
    error = future.json()["error"]
    assert future.status_code == 400 and error["code"] == -32022
    assert error["data"]["requested"] == "2030-03-03" and CURRENT in error["data"]["supported"]
    assert not Activity.objects.exclude(outcome=Activity.Outcome.INVALID).exists()


def test_bad_content_and_message_shapes_are_refused(reader):
    assert _send(reader, "{}", content_type="text/plain").status_code == 415
    assert (
        _send(reader, {}, {"Accept": "application/json, text/event-stream;q=0"}).status_code == 406
    )
    assert _send(reader, b" " * 65537).status_code == 413
    for raw in (b"{", b"\xff", b'{"k":1,"k":2}', b"1e999", rb'"\ud800"', rb'"\u0000"'):
        reply = _send(reader, raw)
        assert reply.status_code == 400 and reply.json()["error"]["code"] == -32700
    for message in ([], [1], {}, {"jsonrpc": "2.0", "method": "ping", "id": False}):
        reply = _send(reader, message)
        assert reply.status_code == 400 and reply.json()["error"]["code"] == -32600
    assert not Activity.objects.exclude(outcome=Activity.Outcome.INVALID).exists()


def test_legacy_handshake_notification_and_headerless_march_fallback(reader):
    for version in ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"):
        initialize = {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": version,
                "capabilities": {},
                "clientInfo": {"name": "Self-reported", "version": "1"},
            },
        }
        reply = _send(reader, initialize).json()
        assert reply["id"] == 0
        assert reply["result"]["protocolVersion"] == (
            "2025-11-25" if version == "2024-11-05" else version
        )
        assert reply["result"]["capabilities"] == {"tools": {}}
    headers = {"MCP-Protocol-Version": "2025-11-25"}
    ready = _send(reader, {"jsonrpc": "2.0", "method": "notifications/initialized"}, headers)
    assert ready.status_code == 202 and not ready.content
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert _send(reader, ping).json() == {"jsonrpc": "2.0", "id": 1, "result": {}}
    catalog = _send(reader, ping | {"method": "tools/list"}, headers)
    assert set(catalog.json()["result"]) == {"tools"}
    assert not Activity.objects.exclude(client_name="Example reader").exists()


def test_rate_limit_and_eligibility_apply_to_every_request(reader):
    Policy.objects.update(calls_per_minute=1)
    assert _modern(reader, "tools/list").status_code == 200
    limited = _modern(reader, "tools/list")
    assert limited.status_code == 429 and limited["Retry-After"]
    assert Activity.objects.get(request_ref=limited["X-Request-ID"]).outcome == "limited"
    User.objects.filter(username="owner").update(is_active=False)
    assert _modern(reader, "tools/list").status_code == 401
