"""Only simulated DNS, TCP and TLS. Exercise the real HTTP parser and registration store."""

import json
import socket
from dataclasses import replace
from io import BytesIO
from unittest.mock import MagicMock, Mock

import pytest
from django.core.exceptions import ValidationError

from accounts.models import User
from assistants import clients
from assistants.models import Client, Policy
from core import https

HOST = "assistant.example"
ID = f"https://{HOST}/client.json"
WEB = "https://app.example/return?view=lab"
LOCAL = "http://127.0.0.1:4700/return"
DOCUMENT = {"client_id": ID, "client_name": "Example reader", "redirect_uris": [WEB, LOCAL]}


@pytest.fixture
def policy(db):
    return Policy(is_enabled=True, metadata_hosts=[HOST])


@pytest.fixture
def manual(db):
    return Client.objects.create(
        client_id=ID,
        name="Registered reader",
        redirect_uris=[WEB, LOCAL],
        changed_by=User.objects.create_user("admin_reader", "admin@example.invalid"),
    )


def _answer(ip):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return family, socket.SOCK_STREAM, 6, "", (ip, 443)


@pytest.fixture(autouse=True)
def network(monkeypatch):
    # Separate mocks for the resolver, the numeric connection and the TLS stream.
    net = MagicMock(
        AF_INET=socket.AF_INET, AF_INET6=socket.AF_INET6, SOCK_STREAM=socket.SOCK_STREAM
    )
    net.getaddrinfo.return_value = [_answer("123.45.67.89")]
    monkeypatch.setattr(https, "socket", net)
    context = MagicMock()
    monkeypatch.setattr(https, "ssl", Mock(create_default_context=Mock(return_value=context)))
    net.stream = context.wrap_socket.return_value.__enter__.return_value
    net.wrap = context.wrap_socket
    net.context = context
    net.tcp = net.socket.return_value.__enter__.return_value
    return net


def _respond(network, body=None, *, status=200, mime="application/json", extra=""):
    if body is None:
        body = json.dumps(DOCUMENT).encode()
    headers = f"HTTP/1.1 {status} Test\r\nContent-Type: {mime}\r\n{extra}\r\n"
    network.stream.makefile.return_value = BytesIO(headers.encode() + body)


def test_manual_takes_precedence_even_when_disabled(policy, network, manual):
    client = clients.resolve(ID, policy)
    assert client == clients.Resolved(ID, manual.name, (WEB, LOCAL), manual.pk)
    assert clients.current(replace(client, redirect_uris=(LOCAL,)), policy)
    assert not clients.current(replace(client, registration_id=None), policy)
    assert not clients.current(replace(client, name="Different"), policy)
    assert not clients.current(replace(client, redirect_uris=()), policy)
    manual.redirect_uris = [WEB]
    manual.save()
    assert not clients.current(client, policy)
    manual.is_active = False
    manual.save()
    with pytest.raises(ValidationError):
        clients.resolve(ID, policy)
    assert not clients.current(replace(client, redirect_uris=(WEB,)), policy)
    network.getaddrinfo.assert_not_called()


def test_off_or_unapproved_demo_cannot_use_either_source(policy, manual, network, monkeypatch):
    registered = clients.resolve(ID, policy)
    for enabled in [True, False]:
        policy.is_enabled = enabled
        monkeypatch.setattr(clients, "demo_allows", Mock(return_value=not enabled))
        assert not clients.current(registered, policy)
        for client_id in [ID, ID + ".other"]:
            with pytest.raises(ValidationError):
                clients.resolve(client_id, policy)
    network.getaddrinfo.assert_not_called()


def test_exact_identifiers():
    assert clients.check_id("manual-1") == "manual-1"
    assert clients.check_host("Assistant.Example") == HOST
    for bad in [None, "", "a b", "new\nline", "a" * 513]:
        with pytest.raises(ValidationError):
            clients.check_id(bad)
    for bad in ["*.example", "localhost", "127.0.0.1", ID, HOST + ":443", "a..example"]:
        with pytest.raises(ValidationError):
            clients.check_host(bad)


@pytest.mark.parametrize("uri", [WEB, LOCAL, "http://[::1]:3900/oauth"])
def test_redirects_match_only_as_registered(uri):
    client = clients.Resolved(ID, "Reader", (clients.check_redirect(uri),))
    assert clients.redirect_allowed(client, uri)
    assert not clients.redirect_allowed(client, uri.upper())
    assert not clients.redirect_allowed(client, uri + "/")
    assert not clients.redirect_allowed(client, uri.replace("00/", "01/").replace("=lab", "=Lab"))


@pytest.mark.parametrize(
    "uri",
    [
        "http://localhost:9700/return",
        "http://127.0.0.1/return",
        "http://[::1]:65536/return",
        "http://app.example/return",
        "https://*.example/return",
        "https://me@app.example/",
        "https://app.example/return#view",
        "https://app.example/../return",
        "https://app.example/return?state",
        "https://app.example/return?%63ode=duplicate",
        "https://app.example/return?iss=other",
        "https://app.example/return\n",
        "/return",
        "https://app.example:0/",
        "https://app.example/*",
        "https://app.example/" + "a" * 2048,
    ],
)
def test_invalid_redirect(uri):
    with pytest.raises(ValidationError):
        clients.check_redirect(uri)


@pytest.mark.parametrize(
    "client_id",
    [
        "reader",
        "http://assistant.example/read",
        "https://sub.assistant.example/read",
        "https://assistant.example:444/client",
        "https://assistant.example/",
        "https://assistant.example//client",
        "https://assistant.example",
        ID + "#",
        ID + "?item=1",
        ID + "/%2E%2E/reader",
    ],
)
def test_unapproved_document_addresses_never_resolve(policy, network, client_id):
    with pytest.raises(ValidationError):
        clients.resolve(client_id, policy)
    network.getaddrinfo.assert_not_called()


def test_public_metadata_connection_and_offline_recheck(policy, network):
    body = json.dumps(DOCUMENT).encode()
    _respond(
        network,
        body,
        mime="application/json; charset=utf-8",
        extra=f"Content-Length: {len(body)}\r\n",
    )
    client = clients.resolve(ID, policy)
    assert client == clients.Resolved(ID, DOCUMENT["client_name"], (WEB, LOCAL))
    assert clients.current(client, policy)
    assert not clients.current(replace(client, registration_id=5), policy)
    policy.metadata_hosts = []
    assert not clients.current(client, policy)
    network.getaddrinfo.assert_called_once_with(HOST + ".", 443, type=socket.SOCK_STREAM)
    network.tcp.connect.assert_called_once_with(("123.45.67.89", 443))
    network.wrap.assert_called_once_with(network.tcp, server_hostname=HOST)
    assert network.context.minimum_version == https.ssl.TLSVersion.TLSv1_2
    request = network.stream.sendall.call_args.args[0]
    assert request.startswith(b"GET /client.json HTTP/1.1\r\nHost: assistant.example\r\n")
    assert b"Accept: application/json\r\n" in request
    assert 0 < network.tcp.settimeout.call_args.args[0] <= clients._TIMEOUT


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.2.3.4",
        "169.254.1.2",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
        "ff02::1",
        "192.0.2.1",
    ],
)
def test_all_addresses_must_be_public(policy, network, ip):
    network.getaddrinfo.return_value.append(_answer(ip))
    with pytest.raises(ValidationError):
        clients.resolve(ID, policy)
    network.socket.assert_not_called()


def test_late_resolution_never_connects(policy, network, monkeypatch):
    monkeypatch.setattr(https, "monotonic", Mock(side_effect=[0, 0, clients._TIMEOUT + 1]))
    with pytest.raises(ValidationError):
        clients.resolve(ID, policy)
    network.tcp.connect.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        {"status": 302, "extra": "Location: https://other.example/client\r\n"},
        {"status": 404},
        {"mime": "text/plain"},
        {"extra": "Content-Encoding: gzip\r\n"},
        {"extra": "Content-Length: 65537\r\n"},
        {"extra": "Content-Length: 999\r\n"},
        {"body": json.dumps(DOCUMENT).encode() + b" " * 65536},
        {"body": b"\xff"},
        {"body": b'{"client_id": "duplicate", ' + json.dumps(DOCUMENT).encode()[1:]},
        {"body": b"[]"},
        {"body": b"{"},
    ],
)
def test_unusable_response_has_one_attempt(policy, network, case):
    _respond(network, **case)
    with pytest.raises(ValidationError):
        clients.resolve(ID, policy)
    network.stream.sendall.assert_called_once()


@pytest.mark.parametrize(
    "change",
    [
        {"client_id": ID.upper()},
        {"client_name": ""},
        {"client_name": "name\nline"},
        {"client_name": "x" * 121},
        {"redirect_uris": WEB},
        {"redirect_uris": []},
        {"redirect_uris": [WEB, None]},
        {"redirect_uris": ["http://app.example/callback"]},
        {"token_endpoint_auth_method": "private_key_jwt"},
        {"grant_types": ["refresh_token"]},
        {"response_types": ["token"]},
        {"token_endpoint_auth_methods_supported": []},
        {"token_endpoint_auth_methods_supported": ["none", "client_secret_post"]},
        {"jwks": {}, "jwks_uri": "https://assistant.example/keys"},
    ],
)
def test_metadata_requires_one_exact_public_client(policy, network, change):
    _respond(network, json.dumps(DOCUMENT | change).encode())
    with pytest.raises(ValidationError):
        clients.resolve(ID, policy)


def test_network_failure_returns_a_content_free_error(policy, network):
    network.getaddrinfo.side_effect = socket.gaierror("Simulated lookup failure")
    with pytest.raises(ValidationError) as error:
        clients.resolve(ID, policy)
    assert "Simulated" not in str(error.value)
    network.socket.assert_not_called()


def test_slow_read_expires_even_when_data_arrives(policy, network, monkeypatch):
    _respond(network)
    # Inactivity never interrupts a successful read. Its total duration still counts.
    monkeypatch.setattr(https, "monotonic", Mock(side_effect=[0] * 5 + [clients._TIMEOUT]))
    with pytest.raises(ValidationError):
        clients.resolve(ID, policy)
    network.stream.sendall.assert_called_once()
