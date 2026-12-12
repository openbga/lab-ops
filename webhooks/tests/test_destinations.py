"""Exercise the wire contract using a local in-memory transport and synthetic data."""

import base64
import hmac
import json
import socket
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest

from core import https
from webhooks import destinations
from webhooks.models import Error, Event

HOST = "receiver.example"
URL = f"https://{HOST}/operations"
RECEIVER = {"system": "partner", "url": URL}


def keys(key):
    return json.dumps({"dispatch": "whsec_" + base64.b64encode(key).decode("ascii")})


@pytest.fixture
def notice(settings):
    settings.WEBHOOK_DESTINATIONS = json.dumps({"dispatch": RECEIVER})
    settings.WEBHOOK_SIGNING_KEYS = keys(bytes(range(32)))
    system = SimpleNamespace(key="partner")
    subscription = SimpleNamespace(
        destination="dispatch", connection=SimpleNamespace(system=system), url=URL
    )
    return SimpleNamespace(
        subscription=subscription,
        event=Event.OPENED,
        event_id=uuid4(),
        number="REQ-000321",
        status_code="",
    )


@pytest.fixture
def channel(monkeypatch):
    # Capture the actual serialized POST without using the network or an external receiver.
    net = MagicMock(
        AF_INET=socket.AF_INET, AF_INET6=socket.AF_INET6, SOCK_STREAM=socket.SOCK_STREAM
    )
    net.getaddrinfo.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))]
    context = MagicMock()
    monkeypatch.setattr(https, "socket", net)
    monkeypatch.setattr(https, "ssl", Mock(create_default_context=Mock(return_value=context)))
    stream = context.wrap_socket.return_value.__enter__.return_value
    stream.makefile.side_effect = lambda *a, **kw: BytesIO(b"HTTP/1.1 204 No Content\r\n\r\n")
    return SimpleNamespace(net=net, context=context, stream=stream)


def posted(channel):
    raw = b"".join(call.args[0] for call in channel.stream.sendall.call_args_list)
    header, body = raw.split(b"\r\n\r\n")
    request, *fields = header.decode("ascii").split("\r\n")
    return request, dict(field.split(": ", 1) for field in fields), body


@pytest.mark.parametrize(
    ("event", "number", "status"),
    [
        (Event.OPENED, "REQ-000321", ""),
        (Event.STATUS, "REQ-000321", ""),
        (Event.CLOSED, "REQ-000321", ""),
        (Event.NC, "NC-000321", "closed"),
        (Event.CAPA, "CAPA-000321", "closed"),
    ],
)
def test_sign_exact_minimal_body(channel, notice, monkeypatch, event, number, status):
    monkeypatch.setattr(destinations, "time", lambda: 1700000000.8)
    notice.event = event
    notice.number = number
    notice.status_code = status
    destinations.deliver(notice)
    request, headers, body = posted(channel)
    assert request == "POST /operations HTTP/1.1"
    assert headers["Host"] == HOST
    assert headers["Content-Type"] == "application/json"
    assert int(headers["Content-Length"]) == len(body)
    assert headers["Webhook-Id"] == str(notice.event_id)
    assert headers["Webhook-Timestamp"] == "1700000000"
    data = {"number": number}
    if status:
        data["status"] = status
    assert json.loads(body) == {"type": event.value, "data": data}
    content = str(notice.event_id).encode() + b".1700000000." + body
    expected = hmac.new(bytes(range(32)), content, "sha256").digest()
    assert headers["Webhook-Signature"] == "v1," + base64.b64encode(expected).decode()
    channel.net.getaddrinfo.assert_called_once_with(HOST + ".", 443, type=socket.SOCK_STREAM)
    channel.net.socket.return_value.__enter__.return_value.connect.assert_called_once_with(
        ("10.1.2.3", 443)
    )
    assert channel.context.wrap_socket.call_args.kwargs["server_hostname"] == HOST


def test_retry_retains_id_and_body_but_signs_again(channel, notice, monkeypatch, settings):
    monkeypatch.setattr(destinations, "time", Mock(side_effect=[1700000000, 1700000030]))
    destinations.deliver(notice)
    _, first, body = posted(channel)
    channel.stream.sendall.reset_mock()
    rotated = bytes(reversed(range(32)))
    settings.WEBHOOK_SIGNING_KEYS = keys(rotated)
    destinations.deliver(notice)
    _, second, retry = posted(channel)
    assert first["Webhook-Id"] == second["Webhook-Id"]
    assert body == retry
    assert second["Webhook-Timestamp"] == "1700000030"
    signed = str(notice.event_id).encode() + b".1700000030." + retry
    expected = hmac.new(rotated, signed, "sha256").digest()
    assert second["Webhook-Signature"] == "v1," + base64.b64encode(expected).decode()


@pytest.mark.parametrize("status", [301, 302, 400, 429, 500])
def test_only_accept_success_and_ignore_response_details(channel, notice, status):
    response = f"HTTP/1.1 {status} partner detail\r\nLocation: https://other.example/\r\n\r\nbody"
    channel.stream.makefile.side_effect = lambda *a, **kw: BytesIO(response.encode())
    with pytest.raises(destinations.DeliveryFailure) as error:
        destinations.deliver(notice)
    assert error.value.code == Error.RESPONSE
    assert "partner detail" not in str(error.value)
    channel.net.getaddrinfo.assert_called_once()


def test_timeout_is_a_fixed_outcome(channel, notice):
    channel.stream.sendall.side_effect = TimeoutError("Receiver details")
    with pytest.raises(destinations.DeliveryFailure) as error:
        destinations.deliver(notice)
    assert error.value.code == Error.UNAVAILABLE
    assert "Receiver details" not in str(error.value)


@pytest.mark.parametrize("setting", ["", "{}", "[]", '{"dispatch":"a","dispatch":"b"}', keys(b"x")])
def test_signing_configuration_required_before_sending(channel, notice, settings, setting):
    settings.WEBHOOK_SIGNING_KEYS = setting
    with pytest.raises(destinations.DeliveryFailure) as error:
        destinations.deliver(notice)
    assert error.value.code == Error.CONFIGURATION
    channel.net.getaddrinfo.assert_not_called()


@pytest.mark.parametrize("change", [{"url": URL + "/new"}, {"system": "second"}])
def test_a_receiver_change_requires_new_approval(channel, notice, settings, change):
    settings.WEBHOOK_DESTINATIONS = json.dumps({"dispatch": RECEIVER | change})
    assert not destinations.current(notice.subscription)
    with pytest.raises(destinations.DeliveryFailure) as error:
        destinations.deliver(notice)
    assert error.value.code == Error.CONFIGURATION
    channel.net.getaddrinfo.assert_not_called()


@pytest.mark.parametrize(
    "address",
    [
        "http://receiver.example",
        "https://receiver.example:443",
        URL + "?x=1",
        URL + "#test",
        URL + "/../status",
        "bad address",
        "https://user@receiver.example",
        None,
    ],
)
def test_approve_only_a_plain_https_address(settings, address):
    settings.WEBHOOK_DESTINATIONS = json.dumps({"dispatch": RECEIVER | {"url": address}})
    assert destinations.destinations("partner") == {}


def test_distinct_names_and_addresses_per_system(settings):
    settings.WEBHOOK_DESTINATIONS = json.dumps(
        {"dispatch": RECEIVER, "second": RECEIVER | {"system": "archive"}}
    )
    assert destinations.destinations("partner") == {"dispatch": URL}
    assert destinations.destinations("archive") == {"second": URL}
    settings.WEBHOOK_DESTINATIONS = json.dumps({"dispatch": RECEIVER, "second": RECEIVER})
    assert destinations.destinations("partner") == {}
    entry = json.dumps(RECEIVER)
    settings.WEBHOOK_DESTINATIONS = '{"dispatch":' + entry + ',"dispatch":' + entry + "}"
    assert destinations.destinations("partner") == {}
