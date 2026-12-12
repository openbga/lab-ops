"""Exercise POP3 at the socket boundary, without contacting a mailbox."""

import socket
import ssl
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from ticket_mail import pop3

LOGIN = b"+OK ready\r\n+OK user\r\n+OK locked\r\n"
HOST = "pop.example.invalid"


@pytest.fixture
def server(settings, monkeypatch):
    settings.TICKET_MAIL_ADDRESS = "desk@example.invalid"
    settings.TICKET_MAIL_POP3_HOST = HOST
    settings.TICKET_MAIL_POP3_PORT = 995
    settings.TICKET_MAIL_POP3_USERNAME = "desk"
    settings.TICKET_MAIL_POP3_PASSWORD = "test phrase"
    settings.TICKET_MAIL_POP3_CA_FILE = ""

    net = MagicMock(SOCK_STREAM=socket.SOCK_STREAM)
    net.getaddrinfo.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.2", 995))]
    context = MagicMock()
    create = Mock(return_value=context)
    monkeypatch.setattr(pop3, "socket", net)
    monkeypatch.setattr(pop3, "ssl", Mock(create_default_context=create))
    tls = context.wrap_socket.return_value.__enter__.return_value

    def reply(data):
        stream = BytesIO(data)
        tls.recv_into.side_effect = stream.readinto
        return stream

    return SimpleNamespace(net=net, create=create, context=context, tls=tls, reply=reply)


def test_partial_settings_request_service_but_cannot_connect(server, settings):
    settings.TICKET_MAIL_POP3_HOST = ""
    settings.TICKET_MAIL_POP3_USERNAME = ""
    settings.TICKET_MAIL_POP3_PASSWORD = ""
    settings.TICKET_MAIL_POP3_PORT = 1995
    assert not pop3.requested()
    settings.TICKET_MAIL_POP3_CA_FILE = "/path/to/ca.pem"
    assert pop3.requested()
    assert not pop3.configured()
    with pytest.raises(pop3.PollError), pop3.connect():
        pytest.fail("connected")
    server.net.getaddrinfo.assert_not_called()
    server.create.assert_not_called()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("HOST", "pop3://pop.example.invalid"),
        ("HOST", "bad host"),
        ("HOST", "127.0.0.999"),
        ("HOST", "-host"),
        ("PORT", 0),
        ("PORT", 65536),
        ("PORT", True),
        ("USERNAME", ""),
        ("USERNAME", "desk\r\nQUIT"),
        ("PASSWORD", "   "),
        ("PASSWORD", "pass\r\nDELE 1"),
        ("PASSWORD", "a" * 506),
        ("CA_FILE", "a\x00b"),
    ],
)
def test_malformed_configuration(server, settings, field, value):
    setattr(settings, "TICKET_MAIL_POP3_" + field, value)
    assert pop3.requested()
    assert not pop3.configured()


def test_identity_ignores_secret_and_ca_rotation(server, settings):
    initial = pop3.mailbox_key()
    assert len(bytes.fromhex(initial)) == 32
    settings.TICKET_MAIL_POP3_HOST = HOST.upper()
    settings.TICKET_MAIL_POP3_PASSWORD = "rotated"
    settings.TICKET_MAIL_POP3_CA_FILE = "/path/to/ca.pem"
    assert pop3.mailbox_key() == initial
    for field, value in (
        ("ADDRESS", "other@example.invalid"),
        ("POP3_HOST", "::1"),
        ("POP3_PORT", 1995),
        ("POP3_USERNAME", "Desk"),
    ):
        name = "TICKET_MAIL_" + field
        previous = getattr(settings, name)
        setattr(settings, name, value)
        assert pop3.configured()
        assert pop3.mailbox_key() != initial
        setattr(settings, name, previous)
    server.net.getaddrinfo.assert_not_called()
    server.create.assert_not_called()


def test_read_only_session_checks_tls_joins_by_number_and_removes_dot_stuffing(server, settings):
    settings.TICKET_MAIL_POP3_CA_FILE = "/path/to/ca.pem"
    settings.MAX_REQUEST_BODY_BYTES = 11
    server.reply(
        LOGIN
        + b"+OK\r\n2 uid!\r\n1 uid!\r\n.\r\n"
        + b"+OK list\r\n1 11\r\n2 120 metadata\r\n.\r\n"
        + b"+OK\r\n..\r\n\r\n...\xff!\r\n.\r\n"
    )
    with pop3.connect() as session:
        items = session.inventory()
        assert items == [pop3.Item(1, "uid!", 11), pop3.Item(2, "uid!", 120)]
        assert session.retrieve(items[0]) == b".\r\n\r\n..\xff!\r\n"
    server.net.getaddrinfo.assert_called_once_with(HOST, 995, type=socket.SOCK_STREAM)
    server.create.assert_called_once_with(cafile="/path/to/ca.pem")
    sock = server.net.socket.return_value
    sock.sendall.assert_not_called()
    server.context.wrap_socket.assert_called_once_with(
        sock.__enter__.return_value, server_hostname=HOST
    )
    assert server.tls.sendall.call_args_list == [
        call(cmd + b"\r\n")
        for cmd in (b"USER desk", b"PASS test phrase", b"UIDL", b"LIST", b"RETR 1")
    ]
    server.context.wrap_socket.return_value.__exit__.assert_called_once()
    sock.__exit__.assert_called_once()


def test_no_cleartext_fallback_or_leaked_error_on_bad_certificate(server):
    server.context.wrap_socket.side_effect = ssl.SSLCertVerificationError(HOST)
    with pytest.raises(pop3.PollError) as caught, pop3.connect():
        pytest.fail("connected")
    assert HOST not in str(caught.value)
    server.create.assert_called_once_with(cafile=None)
    server.net.socket.return_value.sendall.assert_not_called()
    server.net.socket.return_value.__exit__.assert_called_once()
    server.tls.sendall.assert_not_called()


def test_slow_trickle_within_one_line_cannot_extend_deadline(server, monkeypatch):
    clock = 0
    monkeypatch.setattr(pop3, "monotonic", lambda: clock)

    def trickle(buffer):
        nonlocal clock
        clock += 4
        buffer[0] = 65
        return 1

    server.tls.recv_into.side_effect = trickle
    with pytest.raises(pop3.PollError), pop3.connect():
        pytest.fail("connected")
    assert server.tls.settimeout.call_args_list == [call(5)] * 7 + [call(2)]
    server.context.wrap_socket.return_value.__exit__.assert_called_once()


def test_rejected_login_does_not_expose_response(server, caplog):
    server.reply(b"+OK\r\n+OK\r\n-ERR rejected test phrase\r\n")
    with pytest.raises(pop3.PollError) as caught, pop3.connect():
        pytest.fail("connected")
    assert "test phrase" not in str(caught.value) + caplog.text
    server.context.wrap_socket.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize(
    "listing",
    [
        b"-ERR UIDL unavailable\r\n",
        b"+OK\r\n1 missing-terminator\r\n",
        b"+OK\r\n1 " + b"a" * 71 + b"\r\n.\r\n",
        b"+OK\r\n1 \xff\r\n.\r\n",
        b"+OK\r\n1 x\r\n1 y\r\n.\r\n+OK\r\n1 0\r\n.\r\n",
        b"+OK\r\n1 x\r\n.\r\n+OK\r\n1 0\r\n1 1\r\n.\r\n",
        b"+OK\r\n1 x\r\n.\r\n+OK\r\n1 -1\r\n.\r\n",
        b"+OK\r\n1 x\r\n.\r\n+OK\r\n2 1\r\n.\r\n",
    ],
)
def test_incomplete_or_ambiguous_inventory_fails_before_retrieval(server, listing):
    server.reply(LOGIN + listing)
    with pop3.connect() as session, pytest.raises(pop3.PollError):
        session.inventory()


def test_maildrop_limit_stops_reading_before_unbounded_inventory(server):
    lines = b"".join(b"%d u%d\r\n" % (i, i) for i in range(1, 12001))
    stream = server.reply(LOGIN + b"+OK\r\n" + lines + b".\r\n")
    with pop3.connect() as session, pytest.raises(pop3.PollError):
        session.inventory()
    assert stream.tell() < len(lines)
    assert server.tls.sendall.call_args == call(b"UIDL\r\n")


def test_refused_retrieval_allows_next_message(server):
    server.reply(LOGIN + b"-ERR gone\r\n+OK\r\nbody\r\n.\r\n")
    with pop3.connect() as session:
        with pytest.raises(pop3.ItemError):
            session.retrieve(pop3.Item(1, "first", 10))
        assert session.retrieve(pop3.Item(2, "second", 6)) == b"body\r\n"


@pytest.mark.parametrize("data", [b"12345\r\n.\r\n", b"x\r\ny\r\nz\r\n.\r\n", b"1234\r\n"])
def test_understated_or_incomplete_message_is_never_returned(server, settings, data):
    settings.MAX_REQUEST_BODY_BYTES = 6
    server.reply(LOGIN + b"+OK\r\n" + data)
    with pop3.connect() as session, pytest.raises(pop3.PollError):
        session.retrieve(pop3.Item(1, "first", 2))


def test_empty_mailbox(server):
    server.reply(LOGIN + b"+OK\r\n.\r\n+OK\r\n.\r\n")
    with pop3.connect() as session:
        assert session.inventory() == []


def test_oversized_declared_item_is_never_requested(server, settings):
    settings.MAX_REQUEST_BODY_BYTES = 10
    server.reply(LOGIN)
    with pop3.connect() as session, pytest.raises(pop3.PollError):
        session.retrieve(pop3.Item(1, "first", 11))
    assert server.tls.sendall.call_args == call(b"PASS test phrase\r\n")


def test_network_errors_are_sanitized_without_masking_caller_errors(server):
    server.reply(LOGIN)
    with pop3.connect() as session, pytest.raises(pop3.PollError) as caught:
        server.tls.recv_into.side_effect = TimeoutError(HOST)
        session.inventory()
    assert HOST not in str(caught.value)
    server.reply(LOGIN)
    with pytest.raises(OSError, match="write failed"), pop3.connect():
        raise OSError("write failed")
