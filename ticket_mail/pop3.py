"""Read a deployment's POP3 mailbox over verified TLS. Only the scheduler connects."""

import io
import ipaddress
import re
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic

from django.conf import settings

from .mime import max_message_bytes

MAX_ITEMS = 10_000
SESSION_SECONDS = 30
IDLE_SECONDS = 5
_DNS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pop3-dns")
_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
_UID = re.compile(rb"([1-9][0-9]{0,4}) ([!-~]{1,70})\r\n")
_SIZE = re.compile(rb"([1-9][0-9]{0,4}) ([0-9]{1,20})(?: [ -~]*)?\r\n")


class PollError(Exception):
    """Never include a server response, address or credentials in job errors."""

    def __init__(self):
        super().__init__("Could not read the ticket mailbox.")


class ItemError(PollError):
    """The server refused one RETR but the next command can still be attempted."""


@dataclass(frozen=True, repr=False)
class Item:
    number: int
    uid: str
    size: int


def requested():
    return any(
        (
            settings.TICKET_MAIL_POP3_HOST,
            settings.TICKET_MAIL_POP3_USERNAME,
            settings.TICKET_MAIL_POP3_PASSWORD,
            settings.TICKET_MAIL_POP3_CA_FILE,
        )
    )


def _valid_host(host):
    if not isinstance(host, str) or not host.isascii() or len(host) > 253 or "%" in host:
        return False
    if ":" in host or re.fullmatch(r"[0-9.]+", host):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return False
        return True
    return all(_LABEL.fullmatch(label) for label in host.split("."))


def configured():
    """Check deployment settings without opening a file or contacting the server."""
    port = settings.TICKET_MAIL_POP3_PORT
    user = settings.TICKET_MAIL_POP3_USERNAME
    password = settings.TICKET_MAIL_POP3_PASSWORD
    ca = settings.TICKET_MAIL_POP3_CA_FILE
    # A 512-byte command leaves 505 bytes after USER or PASS, a space and CRLF.
    return bool(
        _valid_host(settings.TICKET_MAIL_POP3_HOST)
        and type(port) is int
        and 1 <= port <= 65535
        and isinstance(user, str)
        and re.fullmatch(r"[!-~]{1,505}", user)
        and isinstance(password, str)
        and re.fullmatch(r"[ -~]{1,505}", password)
        and password.strip()
        and isinstance(ca, str)
        and ca.isprintable()
        and (not ca or ca.strip())
    )


def mailbox_key():
    fields = (
        settings.TICKET_MAIL_ADDRESS.lower(),
        settings.TICKET_MAIL_POP3_HOST.lower(),
        str(settings.TICKET_MAIL_POP3_PORT),
        settings.TICKET_MAIL_POP3_USERNAME,
    )
    return sha256("\0".join(fields).encode()).hexdigest()


def _timeout(deadline):
    left = deadline - monotonic()
    if left <= 0:
        raise PollError
    return min(left, IDLE_SECONDS)


def _dial(host, port, deadline):
    # getaddrinfo has no timeout. Bound the scheduler's wait and resolver threads.
    lookup = _DNS.submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    try:
        answers = lookup.result(timeout=_timeout(deadline))
    finally:
        lookup.cancel()
    for family, kind, proto, _, address in answers:
        timeout = _timeout(deadline)
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            sock.connect(address)
            return sock
        except OSError:
            sock.close()
    raise PollError


class _Reader(io.RawIOBase):
    """Apply the session deadline on every socket read, even within one slow line."""

    def __init__(self, tls, deadline):
        self.tls = tls
        self.deadline = deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        self.tls.settimeout(_timeout(self.deadline))
        return self.tls.recv_into(buffer)


class _Session:
    def __init__(self, tls, reader, deadline):
        self.tls = tls
        self.reader = reader
        self.deadline = deadline

    def _line(self, limit=512):
        try:
            line = self.reader.readline(limit)
        except OSError:
            raise PollError from None
        if not line.endswith(b"\r\n"):
            raise PollError
        return line

    def login(self):
        self._command()  # Consume the greeting before sending credentials.
        self._command(b"USER " + settings.TICKET_MAIL_POP3_USERNAME.encode("ascii"))
        self._command(b"PASS " + settings.TICKET_MAIL_POP3_PASSWORD.encode("ascii"))

    def _command(self, command=b""):
        if command:
            try:
                self.tls.settimeout(_timeout(self.deadline))
                self.tls.sendall(command + b"\r\n")
            except OSError:
                raise PollError from None
        response = self._line()
        status = response[:-2].partition(b" ")[0]
        if status == b"-ERR" and command.startswith(b"RETR "):
            raise ItemError
        if status != b"+OK":
            raise PollError

    def _listing(self, command, pattern):
        self._command(command)
        values = {}
        while (line := self._line()) != b".\r\n":
            match = pattern.fullmatch(line)
            if not match or len(values) >= MAX_ITEMS:
                raise PollError
            number = int(match[1])
            if number in values:
                raise PollError
            values[number] = match[2]
        return values

    def inventory(self):
        uids = self._listing(b"UIDL", _UID)
        sizes = self._listing(b"LIST", _SIZE)
        if uids.keys() != sizes.keys():
            raise PollError
        # RFC 1939 permits identical copies to share a UID. Preserve both for the job.
        return [Item(n, uids[n].decode("ascii"), int(sizes[n])) for n in sorted(uids)]

    def retrieve(self, item):
        limit = max_message_bytes()
        if item.size > limit:
            raise PollError
        self._command(b"RETR %d" % item.number)
        # Bound the bytes actually read, even if LIST understated the size. Allow
        # one extra dot for byte-stuffing and always leave room for the terminator.
        message = bytearray()
        while True:
            line = self._line(max(3, limit - len(message) + 1))
            if line == b".\r\n":
                return bytes(message)
            line = line.removeprefix(b".")
            if len(message) + len(line) > limit:
                raise PollError
            message.extend(line)


@contextmanager
def connect():
    if not configured():
        raise PollError
    host = settings.TICKET_MAIL_POP3_HOST
    deadline = monotonic() + SESSION_SECONDS
    with ExitStack() as stack:
        try:
            context = ssl.create_default_context(cafile=settings.TICKET_MAIL_POP3_CA_FILE or None)
            sock = stack.enter_context(_dial(host, settings.TICKET_MAIL_POP3_PORT, deadline))
            sock.settimeout(_timeout(deadline))
            tls = stack.enter_context(context.wrap_socket(sock, server_hostname=host))
            reader = stack.enter_context(io.BufferedReader(_Reader(tls, deadline)))
            session = _Session(tls, reader, deadline)
            session.login()
        except OSError, ValueError, OverflowError:
            raise PollError from None
        # Close without QUIT. Some providers remove retrieved messages on entering
        # the UPDATE state even without an explicit deletion (RFC 1939 §8).
        yield session
