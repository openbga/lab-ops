"""Exact manual registrations and public clients on approved metadata hosts."""

import json
import re
from dataclasses import dataclass
from http.client import HTTPException
from urllib.parse import parse_qsl, unquote, urlsplit

from django.core.exceptions import ValidationError

from core import https

from .base import demo_allows
from .models import Client

_MAX_BYTES = 64 * 1024
_TIMEOUT = 5
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_URI = re.compile(r"[a-zA-Z0-9._~:/?\[\]@!$&'()+,;=%-]+")
_RESPONSE_KEYS = {
    "code",
    "iss",
    "state",
    "error",
    "error_description",
    "error_uri",
    "access_token",
    "token_type",
    "id_token",
}
_INVALID = "This assistant is unavailable."


@dataclass(frozen=True)
class Resolved:
    client_id: str
    name: str
    redirect_uris: tuple[str, ...]
    registration_id: int | None = None


def check_host(raw):
    """Only DNS names, in ASCII form. Policy contains no ports or suffix patterns."""
    if isinstance(raw, str) and raw.isascii() and len(raw) <= 253:
        labels = raw.lower().split(".")
        if (
            len(labels) > 1
            and all(_LABEL.fullmatch(label) for label in labels)
            and labels[-1][0].isalpha()
            and labels[-1] not in {"localhost", "local"}
        ):
            return raw.lower()
    raise ValidationError("Enter a host name such as assistant.example, without a port or path.")


def check_id(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[!-~]{1,512}", raw):
        raise ValidationError("Enter up to 512 visible ASCII characters without spaces.")
    return raw


def check_name(raw):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 120 or not raw.isprintable():
        raise ValidationError("Enter an assistant name of up to 120 printable characters.")
    return raw


def _url(raw):
    if (
        not isinstance(raw, str)
        or len(raw) > 2048
        or not _URI.fullmatch(raw)
        or re.search(r"%(?![a-fA-F0-9]{2})", raw)
    ):
        raise ValueError
    url = urlsplit(raw)
    if not url.hostname or "@" in url.netloc or url.netloc.endswith(":") or url.port == 0:
        raise ValueError
    if any(unquote(part) in {".", ".."} for part in url.path.split("/")):
        raise ValueError
    if url.scheme == "https":
        if "[" in url.netloc or "]" in url.netloc:
            raise ValueError
        check_host(url.hostname)
    elif url.scheme != "http" or not re.fullmatch(
        r"(?:127\.0\.0\.1|\[::1\]):[1-9][0-9]{0,4}", url.netloc
    ):
        raise ValueError
    return url


def check_redirect(raw):
    try:
        url = _url(raw)
    except ValueError, ValidationError:
        raise ValidationError(
            "Use an exact HTTPS callback or HTTP on 127.0.0.1 or [::1] with a fixed port."
        ) from None
    if any(key in _RESPONSE_KEYS for key, _ in parse_qsl(url.query, keep_blank_values=True)):
        raise ValidationError("Remove OAuth response parameters from the callback address.")
    return raw


def redirect_allowed(client, uri):
    """Native clients must also register the exact port that will receive the response."""
    return uri in client.redirect_uris


def _metadata_url(client_id, policy):
    try:
        url = _url(client_id)
    except ValueError, ValidationError:
        raise ValidationError(_INVALID) from None
    if (
        url.scheme != "https"
        or url.hostname not in policy.metadata_hosts
        or url.port not in (None, 443)
        or url.path in ("", "/")
        or url.path.startswith("//")
        or "?" in client_id
    ):
        raise ValidationError(_INVALID)
    return url


def _fetch(url):
    deadline = https.monotonic() + _TIMEOUT
    with https.connection(url.hostname, deadline) as http:
        http.request("GET", url.path, headers={"Accept": "application/json"})
        with http.getresponse() as response:
            if (
                response.status != 200
                or not re.fullmatch(
                    r"application/(?:[\w.-]+\+)?json", response.headers.get_content_type()
                )
                or response.headers.get("Content-Encoding", "identity") != "identity"
                or (response.length is not None and response.length > _MAX_BYTES)
            ):
                raise ValidationError(_INVALID)
            data = response.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES or response.length:
                raise ValidationError(_INVALID)
            https.remaining(deadline)
            return data


def _unique_object(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError
    return obj


def _invalid_constant(value):
    raise ValueError


def _supports(doc, field, required):
    values = doc.get(field, [required])
    return (
        isinstance(values, list) and all(isinstance(v, str) for v in values) and required in values
    )


def _metadata(client_id, policy):
    url = _metadata_url(client_id, policy)
    try:
        data = _fetch(url).decode("utf-8")
        doc = json.loads(data, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except OSError, HTTPException, ValueError, RecursionError:
        raise ValidationError(_INVALID) from None
    # Only the public authorization-code flow is implemented here.
    if (
        not isinstance(doc, dict)
        or doc.get("client_id") != client_id
        or not _supports(doc, "grant_types", "authorization_code")
        or not _supports(doc, "response_types", "code")
        or not _supports(doc, "token_endpoint_auth_methods_supported", "none")
        or any(
            method.startswith("client_secret_")
            for method in doc.get("token_endpoint_auth_methods_supported", [])
        )
        or doc.get("token_endpoint_auth_method", "none") != "none"
        or ("jwks" in doc and "jwks_uri" in doc)
        or "client_secret" in doc
        or "client_secret_expires_at" in doc
    ):
        raise ValidationError(_INVALID)
    return _resolved(client_id, doc.get("client_name"), doc.get("redirect_uris"))


def _resolved(client_id, name, redirects, pk=None):
    if not isinstance(redirects, (list, tuple)) or not redirects:
        raise ValidationError(_INVALID)
    return Resolved(client_id, check_name(name), tuple(map(check_redirect, redirects)), pk)


def _registration(client_id, policy):
    if not policy.is_enabled or not demo_allows(check_id(client_id)):
        raise ValidationError(_INVALID)
    registration = Client.objects.filter(client_id=client_id).first()
    if registration is None:
        return None
    if not registration.is_active:
        raise ValidationError(_INVALID)
    return _resolved(client_id, registration.name, registration.redirect_uris, registration.pk)


def resolve(client_id, policy) -> Resolved:
    return _registration(client_id, policy) or _metadata(client_id, policy)


def current(client: Resolved, policy) -> bool:
    """Recheck under the policy lock, without network I/O. Grants store one chosen URI."""
    try:
        manual = _registration(client.client_id, policy)
        if manual:
            return (
                manual.registration_id == client.registration_id
                and manual.name == client.name
                and bool(client.redirect_uris)
                and all(redirect_allowed(manual, uri) for uri in client.redirect_uris)
            )
        _metadata_url(client.client_id, policy)
        _resolved(client.client_id, client.name, client.redirect_uris)
        return client.registration_id is None
    except ValidationError:
        return False
