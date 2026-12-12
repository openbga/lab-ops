"""Versioned field encryption. Key material comes only from the deployment."""

import base64
import binascii
import hmac
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.views.decorators.debug import sensitive_variables

_PREFIX = "labops:v1:"
_NAME = re.compile(r"[a-zA-Z0-9_-]{1,32}")
_NONCE_BYTES = 12
_BAD_CONFIG = "Use distinct id:base64 pairs with 32-byte keys in DATA_ENCRYPTION_KEYS."


class ProtectionError(RuntimeError):
    """Never carry a stored value, decoded data or key material into an error page."""

    def __init__(self):
        super().__init__("Cannot read protected data. Check the deployment keys and stored data.")


@sensitive_variables()
def parse_keys(value: str) -> dict[str, bytes]:
    """First key writes. Retain previous keys through offline rotation and verification."""
    keys = {}
    if not value.strip():
        return keys
    for pair in value.split(","):
        name, _, encoded = pair.strip().partition(":")
        try:
            key = base64.b64decode(encoded, altchars=b"-_", validate=True)
        except ValueError, binascii.Error:
            raise ImproperlyConfigured(_BAD_CONFIG) from None
        if not _NAME.fullmatch(name) or len(key) != 32 or name in keys or key in keys.values():
            raise ImproperlyConfigured(_BAD_CONFIG)
        keys[name] = key
    return keys


def enabled() -> bool:
    return bool(settings.DATA_ENCRYPTION_KEYS)


def active_id() -> str:
    return next(iter(settings.DATA_ENCRYPTION_KEYS), "")


@sensitive_variables()
def is_protected(text: str) -> bool:
    return isinstance(text, str) and text.startswith(_PREFIX)


@sensitive_variables()
def current_key(text: str) -> bool:
    """Use only after authenticating the value with reveal()."""
    return enabled() and text.startswith(f"{_PREFIX}{active_id()}:")


@sensitive_variables()
def _derive(name: str, purpose: str, operation: str) -> bytes:
    material = settings.DATA_ENCRYPTION_KEYS.get(name)
    if material is None:
        raise ProtectionError()
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"OpenBGA Lab Ops/v1/{operation}/{purpose}".encode(),
    ).derive(material)


@sensitive_variables()
def protect(text: str, *, purpose: str) -> str:
    if not enabled():
        return text
    name = active_id()
    header = f"{_PREFIX}{name}:"
    nonce = os.urandom(_NONCE_BYTES)
    cipher = AESGCM(_derive(name, purpose, "encrypt"))
    sealed = cipher.encrypt(nonce, text.encode(), header.encode())
    return header + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")


@sensitive_variables()
def reveal(text: str, *, purpose: str) -> str:
    if not is_protected(text):
        if not enabled() and isinstance(text, str):
            return text
        raise ProtectionError()
    name, _, encoded = text[len(_PREFIX) :].partition(":")
    if not _NAME.fullmatch(name):
        raise ProtectionError()
    cipher = AESGCM(_derive(name, purpose, "encrypt"))
    try:
        raw = base64.b64decode(encoded, altchars=b"-_", validate=True)
        if len(raw) < _NONCE_BYTES + 16 or base64.urlsafe_b64encode(raw).decode("ascii") != encoded:
            raise ProtectionError()
        data = cipher.decrypt(raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], f"{_PREFIX}{name}:".encode())
        return data.decode()
    except InvalidTag, ValueError, binascii.Error:
        raise ProtectionError() from None


@sensitive_variables()
def digest(text: str, *, purpose: str) -> str:
    """Keyed exact comparison only. Never use an unkeyed hash when the key is absent."""
    key = _derive(active_id(), purpose, "search")
    return hmac.digest(key, text.encode(), "sha256").hex()
