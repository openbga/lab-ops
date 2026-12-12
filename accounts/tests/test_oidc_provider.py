"""One synthetic issuer, in-memory signing keys and local HTTP responses only."""

import base64
import json
from hashlib import sha256
from http.client import HTTPResponse
from io import BytesIO
from time import time
from unittest.mock import MagicMock, Mock, call
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.urls import reverse

from accounts import oidc
from accounts.models import SignInFactor, StaffIdentity

from .test_staff_sso import assert_signed_in

ISSUER = "https://login.example/Staff/"
CLIENT = "test:registration"
CALLBACK = "https://lab.example/accounts/staff/callback/"
VERIFIER = "synthetic-verifier-" + "V" * 32
METADATA = {
    "issuer": ISSUER,
    "authorization_endpoint": "https://login.example/authorize?language=en",
    "token_endpoint": "https://login.example/token",
    "jwks_uri": "https://keys.example/staff",
    "response_types_supported": ["code"],
    "id_token_signing_alg_values_supported": ["RS256"],
}


@pytest.fixture(autouse=True)
def connection(settings, monkeypatch):
    settings.PUBLIC_URL = "https://lab.example/"
    settings.STAFF_OIDC_ISSUER = ISSUER
    settings.STAFF_OIDC_CLIENT_ID = CLIENT
    settings.STAFF_OIDC_CLIENT_SECRET = "example + value"
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = False
    transport = MagicMock()
    monkeypatch.setattr(oidc.https, "connection", transport)
    return transport


def _response(document, *, status=200, mime="application/json"):
    data = document if isinstance(document, bytes) else json.dumps(document).encode()
    headers = f"HTTP/1.1 {status} Test\r\nContent-Type: {mime}\r\n\r\n"
    sock = Mock()
    sock.makefile.return_value = BytesIO(headers.encode() + data)
    response = HTTPResponse(sock)
    response.begin()
    return response


@pytest.fixture
def http(connection):
    return connection.return_value.__enter__.return_value


def test_settings_are_local_and_exact(settings, connection):
    provider = oidc.provider()
    assert provider.issuer == ISSUER
    assert provider.redirect_uri == CALLBACK
    assert provider.trust_second_factor is False
    assert settings.STAFF_OIDC_CLIENT_SECRET not in repr(provider)
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = True
    assert oidc.provider().trust_second_factor is True
    connection.assert_not_called()


@pytest.mark.parametrize(
    "key,value",
    [
        ("PUBLIC_URL", ""),
        ("PUBLIC_URL", "http://lab.example"),
        ("PUBLIC_URL", "https://lab.example/department"),
        ("STAFF_OIDC_ISSUER", ""),
        ("STAFF_OIDC_ISSUER", "http://login.example"),
        ("STAFF_OIDC_ISSUER", "https://login.example:8000"),
        ("STAFF_OIDC_ISSUER", "https://login.example?department=staff"),
        ("STAFF_OIDC_ISSUER", "https://login.example#staff"),
        ("STAFF_OIDC_ISSUER", "https://user@login.example"),
        ("STAFF_OIDC_CLIENT_ID", " "),
        ("STAFF_OIDC_CLIENT_SECRET", ""),
        ("STAFF_OIDC_TRUST_SECOND_FACTOR", "false"),
    ],
)
def test_incomplete_setup_keeps_provider_off(settings, connection, key, value):
    setattr(settings, key, value)
    assert oidc.provider() is None
    connection.assert_not_called()


def _authorize():
    return oidc.authorize(oidc.provider(), state="state", nonce="nonce", verifier=VERIFIER)


def test_authorization_requests_only_openid_with_pkce(http):
    http.getresponse.return_value = _response(METADATA)
    location = urlsplit(_authorize())
    assert (location.scheme, location.netloc, location.path) == (
        "https",
        "login.example",
        "/authorize",
    )
    assert parse_qs(location.query) == {
        "language": ["en"],
        "client_id": [CLIENT],
        "redirect_uri": [CALLBACK],
        "response_type": ["code"],
        "scope": ["openid"],
        "state": ["state"],
        "nonce": ["nonce"],
        "code_challenge": ["qROiaigZOfjt_7ae1jy1CsQfg0PTxswDI2umnZ5LS9w"],
        "code_challenge_method": ["S256"],
    }
    assert http.request.call_args.args[:2] == ("GET", "/Staff/.well-known/openid-configuration")


@pytest.mark.parametrize(
    "change",
    [
        {"issuer": ISSUER.rstrip("/")},
        {"authorization_endpoint": "http://login.example/authorize"},
        {"token_endpoint": "https://login.example:8080/token"},
        {"jwks_uri": None},
        {"token_endpoint_auth_methods_supported": ["client_secret_post"]},
        {"code_challenge_methods_supported": ["plain"]},
        {"id_token_signing_alg_values_supported": ["ES256"]},
    ],
)
def test_incompatible_discovery_stops_before_redirect(http, change):
    http.getresponse.return_value = _response(METADATA | change)
    with pytest.raises(oidc.Unavailable):
        _authorize()


def test_unavailable_provider_replies_never_redirect_or_expose_details(http, caplog):
    for response in [
        _response(METADATA, status=302),
        _response(METADATA, mime="text/plain"),
        _response(b" " * oidc._MAX_BYTES + json.dumps(METADATA).encode()),
        _response(b"not json"),
        TimeoutError("private details"),
    ]:
        http.getresponse.side_effect = [response]
        with pytest.raises(oidc.Unavailable) as error:
            _authorize()
        assert not str(error.value)
        assert error.value.__context__ is None
    assert "private details" not in caplog.text


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _responses(http, signing_key, *, claims=None, key=None):
    now = int(time())
    payload = {
        "iss": ISSUER,
        "sub": "Case-Sensitive:42",
        "aud": CLIENT,
        "iat": now,
        "exp": now + 300,
        "nonce": "nonce",
    }
    token = jwt.encode(
        payload | (claims or {}), signing_key, algorithm="RS256", headers={"kid": "current"}
    )
    public = jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key(), as_dict=True)
    jwk = public | {"kid": "current", "use": "sig"} | (key or {})
    http.getresponse.side_effect = [
        _response(METADATA),
        _response({"id_token": token, "access_token": "unused"}),
        _response({"keys": [jwk]}, mime="application/jwk-set+json"),
    ]


def _identify():
    return oidc.identify(oidc.provider(), code="example code", nonce="nonce", verifier=VERIFIER)


@pytest.mark.django_db
def test_signed_response_completes_the_original_staff_sign_in(client, make_user, http, signing_key):
    """Only the provider transport is simulated, from sign-in to local session history."""
    link = StaffIdentity.objects.create(
        user=make_user("east_team", "technical"),
        linked_by=make_user("provider_owner", is_staff=True, is_superuser=True),
        issuer=ISSUER,
        subject="Case-Sensitive:42",
    )
    http.getresponse.side_effect = [_response(METADATA)]
    start = client.post(reverse("staff_sso_begin"), {"next": "/requests/"})
    query = parse_qs(urlsplit(start.url).query)
    assert query["redirect_uri"] == [CALLBACK]
    _responses(http, signing_key, claims={"nonce": query["nonce"][0]})
    result = client.get(
        reverse("staff_sso_callback"), {"state": query["state"][0], "code": "example-code"}
    )
    assert result.url == "/requests/"
    exchange = http.request.call_args_list[-2]
    verifier = parse_qs(exchange.args[2])[b"code_verifier"][0]
    challenge = base64.urlsafe_b64encode(sha256(verifier).digest()).rstrip(b"=").decode()
    assert query["code_challenge"] == [challenge]
    assert_signed_in(client, link, SignInFactor.OIDC)


def test_token_endpoint_failure_keeps_provider_details_private(http, caplog):
    http.getresponse.side_effect = [
        _response(METADATA),
        _response({"error": "invalid_grant", "error_description": "private details"}),
    ]
    with pytest.raises(oidc.Unavailable) as error:
        _identify()
    assert not str(error.value)
    assert "private details" not in caplog.text


def test_exchange_returns_only_verified_subject(signing_key, connection, http):
    _responses(http, signing_key, claims={"aud": [CLIENT], "azp": CLIENT})
    assert _identify() == "Case-Sensitive:42"
    deadline = connection.call_args_list[0].args[1]
    assert 0 < deadline - oidc.https.monotonic() <= oidc._TIMEOUT
    assert connection.call_args_list == [
        call("login.example", deadline, private_network=True),
        call("login.example", deadline, private_network=True),
        call("keys.example", deadline, private_network=False),
    ]
    discovery, exchange, keys = http.request.call_args_list
    assert discovery.args[:2] == ("GET", "/Staff/.well-known/openid-configuration")
    assert keys.args[:2] == ("GET", "/staff")
    for request in (discovery, keys):
        assert "Authorization" not in request.args[3]
    method, path, body, headers = exchange.args
    assert (method, path) == ("POST", "/token")
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"
    scheme, credentials = headers["Authorization"].split()
    assert scheme == "Basic"
    assert base64.b64decode(credentials) == b"test%3Aregistration:example+%2B+value"
    assert parse_qs(body.decode("ascii")) == {
        "grant_type": ["authorization_code"],
        "code": ["example code"],
        "redirect_uri": [CALLBACK],
        "code_verifier": [VERIFIER],
    }


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": ISSUER.lower()},
        {"aud": "other"},
        {"aud": [CLIENT, "other"], "azp": CLIENT},
        {"azp": "other"},
        {"exp": 1},
        {"iat": None},
        {"iat": "1"},
        {"iat": 4102444800},
        {"nonce": "different"},
        {"sub": ""},
        {"sub": "s" * 256},
    ],
)
def test_id_token_must_match_the_sign_in(signing_key, http, claims):
    _responses(http, signing_key, claims=claims)
    with pytest.raises(oidc.Unavailable) as error:
        _identify()
    assert not str(error.value)


@pytest.mark.parametrize("change", [{"kid": "previous"}, {"use": "enc"}, {"alg": "RS512"}])
def test_key_must_match_the_token(signing_key, http, change):
    _responses(http, signing_key, key=change)
    with pytest.raises(oidc.Unavailable):
        _identify()


def test_retired_signing_key_no_longer_verifies(signing_key, http):
    replacement = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = jwt.algorithms.RSAAlgorithm.to_jwk(replacement.public_key(), as_dict=True)
    _responses(http, signing_key, key=public)
    with pytest.raises(oidc.Unavailable):
        _identify()
