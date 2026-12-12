"""Staff sign-in through one deployment-selected OpenID Connect provider."""

import base64
import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from http.client import HTTPException
from urllib.parse import parse_qsl, quote_plus, unquote, urlencode, urlsplit

import jwt
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_domain_name
from django.urls import reverse
from django.utils.http import MAX_URL_REDIRECT_LENGTH
from django.views.decorators.debug import sensitive_variables

from core import https

from .models import valid_subject

_MAX_BYTES = 256 * 1024
_TIMEOUT = 5
_JSON_TYPES = ("application/json", "application/jwk-set+json")
_HTTPS = URLValidator(schemes=["https"])
_ERRORS = (
    OSError,
    HTTPException,
    ValidationError,
    ValueError,
    TypeError,
    KeyError,
    OverflowError,
    RecursionError,
    jwt.PyJWTError,
)


class Unavailable(Exception):
    """A provider failure carries no details to the sign-in page or logs."""


@dataclass(frozen=True)
class Provider:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str
    trust_second_factor: bool


def _endpoint(raw, *, origin=False):
    _HTTPS(raw)
    if not re.fullmatch(r"[a-zA-Z0-9._~:/?\[\]@!$&'()*+,;=%-]+", raw):
        raise ValueError
    url = urlsplit(raw)
    if "@" in url.netloc or url.port == 0 or re.search(r"%(?![a-fA-F0-9]{2})", raw):
        raise ValueError
    if origin:
        if url.path not in ("", "/") or "?" in raw:
            raise ValueError
    else:
        validate_domain_name(url.hostname)
        if url.port not in (None, 443) or url.hostname.endswith(".") or url.path.startswith("//"):
            raise ValueError
        if any(unquote(part) in (".", "..") for part in url.path.split("/")):
            raise ValueError
    return url


@sensitive_variables()
def provider() -> Provider | None:
    """Read local settings only. Keep local sign-in available with a partial setup."""
    issuer = settings.STAFF_OIDC_ISSUER
    client_id = settings.STAFF_OIDC_CLIENT_ID
    secret = settings.STAFF_OIDC_CLIENT_SECRET
    trust = settings.STAFF_OIDC_TRUST_SECOND_FACTOR
    if not all(
        isinstance(v, str) and v.strip() and v.isprintable() for v in (issuer, client_id, secret)
    ):
        return None
    if not isinstance(trust, bool) or "?" in issuer or len(issuer) > 2048:
        return None
    try:
        _endpoint(issuer)
        _endpoint(settings.PUBLIC_URL, origin=True)
    except ValueError, ValidationError:
        return None
    callback = settings.PUBLIC_URL.rstrip("/") + reverse("staff_sso_callback")
    return Provider(issuer, client_id, secret, callback, trust)


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


@sensitive_variables()
def _request(provider, url, deadline, *, body=None, authorization=None):
    headers = {"Accept": ", ".join(_JSON_TYPES)}
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers["Authorization"] = authorization
    path = (url.path or "/") + ("?" + url.query if url.query else "")
    # Only the host explicitly named by the operator may use private addresses.
    private = url.hostname == urlsplit(provider.issuer).hostname
    with https.connection(url.hostname, deadline, private_network=private) as http:
        http.request("POST" if body is not None else "GET", path, body, headers)
        with http.getresponse() as response:
            if (
                response.status != 200
                or response.headers.get_content_type() not in _JSON_TYPES
                or response.headers.get("Content-Encoding", "identity") != "identity"
                or (response.length is not None and response.length > _MAX_BYTES)
            ):
                raise Unavailable
            data = response.read(_MAX_BYTES + 1)
            https.remaining(deadline)
            if response.length or len(data) > _MAX_BYTES:
                raise Unavailable
    doc = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(doc, dict) or "error" in doc:
        raise Unavailable
    return doc


def _discover(provider, deadline):
    base = provider.issuer.removesuffix("/")
    url = urlsplit(base + "/.well-known/openid-configuration")
    metadata = _request(provider, url, deadline)
    if metadata.get("issuer") != provider.issuer:
        raise Unavailable
    for key, required in (
        ("response_types_supported", "code"),
        ("grant_types_supported", "authorization_code"),
        ("token_endpoint_auth_methods_supported", "client_secret_basic"),
        ("code_challenge_methods_supported", "S256"),
        ("id_token_signing_alg_values_supported", "RS256"),
    ):
        values = metadata.get(key, [required])
        if not isinstance(values, list) or required not in values:
            raise Unavailable
    return (
        _endpoint(metadata["authorization_endpoint"]),
        _endpoint(metadata["token_endpoint"]),
        _endpoint(metadata["jwks_uri"]),
    )


@sensitive_variables()
def authorize(provider, *, state, nonce, verifier) -> str:
    try:
        endpoint, _, _ = _discover(provider, https.monotonic() + _TIMEOUT)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        parameters = {
            "client_id": provider.client_id,
            "redirect_uri": provider.redirect_uri,
            "response_type": "code",
            "scope": "openid",
            "state": state,
            "nonce": nonce,
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"="),
            "code_challenge_method": "S256",
        }
        if any(key in parameters for key, _ in parse_qsl(endpoint.query, keep_blank_values=True)):
            raise Unavailable
        separator = "&" if endpoint.query else "?"
        location = endpoint.geturl() + separator + urlencode(parameters)
        if len(location) > MAX_URL_REDIRECT_LENGTH:
            raise Unavailable
        return location
    except _ERRORS:
        pass
    raise Unavailable


@sensitive_variables()
def _exchange(provider, endpoint, deadline, code, verifier):
    credentials = quote_plus(provider.client_id) + ":" + quote_plus(provider.client_secret)
    basic = base64.b64encode(credentials.encode("ascii")).decode("ascii")
    body = urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": provider.redirect_uri,
            "code_verifier": verifier,
        }
    ).encode("ascii")
    reply = _request(provider, endpoint, deadline, body=body, authorization="Basic " + basic)
    return reply["id_token"]


@sensitive_variables()
def _signing_key(token, key_set):
    # The header can only select a published key. It never supplies a URL or algorithm.
    header = jwt.get_unverified_header(token)
    if header.get("alg") != "RS256" or not header.get("kid"):
        raise Unavailable
    keys = key_set["keys"]
    if not isinstance(keys, list):
        raise Unavailable
    (key,) = [
        key
        for key in keys
        if isinstance(key, dict)
        and key.get("kid") == header["kid"]
        and key.get("kty") == "RSA"
        and key.get("alg", "RS256") == "RS256"
        and key.get("use", "sig") == "sig"
        and key.get("key_ops", ["verify"]) == ["verify"]
    ]
    if "d" in key or not all(isinstance(key[k], str) for k in ("n", "e")):
        raise Unavailable
    return jwt.PyJWK.from_dict(key, algorithm="RS256")


@sensitive_variables()
def identify(provider, *, code, nonce, verifier) -> str:
    """Only the exact subject of a verified ID token leaves this exchange."""
    try:
        deadline = https.monotonic() + _TIMEOUT
        _, endpoint, jwks = _discover(provider, deadline)
        token = _exchange(provider, endpoint, deadline, code, verifier)
        key = _signing_key(token, _request(provider, jwks, deadline))
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=provider.issuer,
            audience=provider.client_id,
            options={
                "require": ["iss", "aud", "sub", "exp", "iat", "nonce"],
                "enforce_minimum_key_length": True,
            },
        )
        # PyJWT checks the times after integer conversion. Require JSON numbers too.
        for name in ("exp", "iat", "nbf"):
            if name in claims and type(claims[name]) not in (int, float):
                raise Unavailable
        # There is only one configured client. No other audience is trusted.
        if (
            claims["aud"] not in (provider.client_id, [provider.client_id])
            or claims.get("azp", provider.client_id) != provider.client_id
            or not hmac.compare_digest(claims["nonce"], nonce)
            or not valid_subject(claims["sub"])
        ):
            raise Unavailable
        return claims["sub"]
    except _ERRORS:
        pass
    raise Unavailable
