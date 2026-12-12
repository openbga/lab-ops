"""Bounded INSTREAM client for a deployment's local ClamAV daemon."""

import socket
import struct
from time import monotonic


class ScannerUnavailable(Exception):
    """No definite scan result. Never copy daemon messages into the job log."""


TIMEOUT_SECONDS = 10
CHUNK_BYTES = 64 * 1024
MAX_RESPONSE = 4096
_SOCKET_ERRORS = (OSError, ValueError, OverflowError)


def _remaining(deadline):
    timeout = deadline - monotonic()
    if timeout <= 0:
        raise ScannerUnavailable
    return timeout


def _exchange(path, data):
    deadline = monotonic() + TIMEOUT_SECONDS
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(_remaining(deadline))
        client.connect(path)
        client.sendall(b"zINSTREAM\x00")
        for offset in range(0, len(data), CHUNK_BYTES):
            chunk = data[offset : offset + CHUNK_BYTES]
            client.settimeout(_remaining(deadline))
            client.sendall(struct.pack("!I", len(chunk)) + chunk)
        client.settimeout(_remaining(deadline))
        client.sendall(b"\x00" * 4)
        reply = bytearray()
        while len(reply) < MAX_RESPONSE:
            client.settimeout(_remaining(deadline))
            block = client.recv(MAX_RESPONSE - len(reply))
            if not block:
                break
            reply.extend(block)
            if b"\x00" in block:
                break
    if reply == b"stream: OK\x00":
        return True
    if (
        reply.startswith(b"stream: ")
        and reply.endswith(b" FOUND\x00")
        and reply[8:-7].strip()
        and b"\x00" not in reply[:-1]
    ):
        return False
    raise ScannerUnavailable


def configured_path():
    from django.conf import settings

    path = settings.ATTACHMENT_SCANNER_SOCKET
    return path if isinstance(path, str) and path.startswith("/") and "\x00" not in path else None


def scan(data):
    """Only the scheduler connects. No pathname or filename is sent with the bytes."""
    path = configured_path()
    if not path:
        raise ScannerUnavailable
    try:
        return _exchange(path, data)
    except _SOCKET_ERRORS:
        raise ScannerUnavailable from None
