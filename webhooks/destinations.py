"""Signed deliveries to exact addresses supplied by the deployment."""

import base64
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from http.client import HTTPException
from time import time
from urllib.parse import urlsplit

from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from core import https

from .models import Error, Event

_KEY = re.compile(r"[-_a-zA-Z0-9]{1,40}")
_HOST_PART = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_ADDRESS = re.compile(
    rf"https://((?:{_HOST_PART}\.)+[a-z](?:[a-z0-9-]*[a-z0-9])?)(/[-_a-zA-Z0-9./~]*)?"
)


class DeliveryFailure(Exception):
    """Only this fixed code may reach delivery history."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Receiver:
    destination: str
    system: str
    url: str


def _unique(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError
    return result


@sensitive_variables()
def _object(raw):
    if isinstance(raw, str):
        try:
            result = json.loads(raw, object_pairs_hook=_unique)
        except ValueError, RecursionError:
            return {}
        if isinstance(result, dict):
            return result
    return {}


def _valid_address(url):
    if not isinstance(url, str) or len(url) > 500:
        return False
    match = _ADDRESS.fullmatch(url)
    if not match:
        return False
    host, path = match.groups()
    return (
        len(host) <= 253
        and len(host.rsplit(".", 1)[1]) <= 63
        and not {".", ".."}.intersection((path or "").split("/"))
    )


@lru_cache(maxsize=4)
def _configured(raw):
    """Reject ambiguous names or two aliases for the same receiver."""
    rows = []
    seen = set()
    for name, item in _object(raw).items():
        if not (
            _KEY.fullmatch(name)
            and isinstance(item, dict)
            and item.keys() == {"system", "url"}
            and isinstance(item["system"], str)
            and _KEY.fullmatch(item["system"])
            and _valid_address(item["url"])
        ):
            return ()
        url = item["url"]
        pair = (item["system"], url if urlsplit(url).path else url + "/")
        if pair in seen:
            return ()
        seen.add(pair)
        rows.append(Receiver(name, item["system"], url))
    return tuple(rows)


def configured():
    raw = settings.WEBHOOK_DESTINATIONS
    return _configured(raw) if isinstance(raw, str) else ()


def destinations(system_key):
    return {row.destination: row.url for row in configured() if row.system == system_key}


def current(subscription):
    urls = destinations(subscription.connection.system.key)
    return urls.get(subscription.destination) == subscription.url


@sensitive_variables()
def _key(name):
    value = _object(settings.WEBHOOK_SIGNING_KEYS).get(name)
    if isinstance(value, str) and value.startswith("whsec_"):
        encoded = value.removeprefix("whsec_")
        try:
            key = base64.b64decode(encoded, validate=True)
        except ValueError:
            pass
        else:
            if len(key) == 32 and base64.b64encode(key).decode("ascii") == encoded:
                return key
    raise DeliveryFailure(Error.CONFIGURATION)


def _payload(delivery):
    # Use only the frozen public number, event and (for quality) status.
    data = {"number": delivery.number}
    if delivery.event in (Event.NC, Event.CAPA):
        data["status"] = delivery.status_code
    return json.dumps({"type": delivery.event, "data": data}, separators=(",", ":")).encode()


@sensitive_variables()
def _headers(delivery, body):
    # Standard Webhooks v1 signs the exact bytes posted, with a new timestamp per attempt.
    identifier = str(delivery.event_id)
    timestamp = str(int(time()))
    content = f"{identifier}.{timestamp}.".encode("ascii") + body
    signature = hmac.digest(_key(delivery.subscription.destination), content, hashlib.sha256)
    return {
        "Content-Type": "application/json",
        "Webhook-Id": identifier,
        "Webhook-Timestamp": timestamp,
        "Webhook-Signature": "v1," + base64.b64encode(signature).decode("ascii"),
    }


@sensitive_variables()
def deliver(delivery):
    """A transport acceptance can precede a local rollback. Keep the identifier on retry."""
    if not current(delivery.subscription):
        raise DeliveryFailure(Error.CONFIGURATION)
    body = _payload(delivery)
    headers = _headers(delivery, body)
    address = urlsplit(delivery.subscription.url)
    deadline = https.monotonic() + 5
    try:
        with https.connection(address.hostname, deadline, private_network=True) as http:
            http.request("POST", address.path or "/", body, headers)
            with http.getresponse() as response:
                # Neither read nor store the receiver's body, headers or reason phrase.
                https.remaining(deadline)
                if not 200 <= response.status < 300:
                    raise DeliveryFailure(Error.RESPONSE)
    except OSError, HTTPException, ValueError, OverflowError:
        raise DeliveryFailure(Error.UNAVAILABLE) from None
