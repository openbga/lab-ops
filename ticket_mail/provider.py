"""Twilio SendGrid Inbound Parse, default multipart format.

The signature authenticates the provider's report. Only its separate SPF and DKIM
fields count towards sender verification, never claims in the email itself.
"""

import base64
import json
import re
import time
from dataclasses import dataclass, replace
from email.parser import HeaderParser
from email.utils import parseaddr

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from attachments import inspection, limits

# Local replay window. The receipt also deduplicates retries, including newly signed ones.
MAX_SKEW_SECONDS = 300
TEXT_LIMIT = 64 * 1024
_UNSAFE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd]")
_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_DOT_ATOM = rf"{_ATOM}(?:\.{_ATOM})*"
_MESSAGE_ID = re.compile(rf"<{_DOT_ATOM}@{_DOT_ATOM}>")


@dataclass(frozen=True, repr=False)
class ParsedMail:
    sender: str = ""
    recipient: str = ""
    subject: str = ""
    body: str = ""
    message_id: str = ""
    in_reply_to: tuple[str, ...] = ()
    references: tuple[str, ...] = ()
    verified: bool = False
    files: tuple[inspection.Inspected, ...] = ()
    issue: str = ""


def _public_key(value):
    try:
        key = serialization.load_der_public_key(base64.b64decode(value, validate=True))
    except ValueError, TypeError, UnsupportedAlgorithm:
        return None
    return key if isinstance(key, ec.EllipticCurvePublicKey) else None


def valid_public_key(value):
    return _public_key(value) is not None


def authentic(headers, raw):
    timestamp = headers.get("X-Twilio-Email-Event-Webhook-Timestamp", "")
    signature = headers.get("X-Twilio-Email-Event-Webhook-Signature", "")
    if (
        not re.fullmatch(r"[0-9]{10}", timestamp)
        or abs(int(time.time()) - int(timestamp)) > MAX_SKEW_SECONDS
    ):
        return False
    key = _public_key(settings.SENDGRID_PARSE_PUBLIC_KEY)
    if key is None:
        return False
    try:
        key.verify(
            base64.b64decode(signature, validate=True),
            timestamp.encode("ascii") + raw,
            ec.ECDSA(hashes.SHA256()),
        )
    except ValueError, InvalidSignature, UnsupportedAlgorithm:
        return False
    return True


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def address(value, *, bare=False):
    """Accept one ASCII mailbox. Envelope addresses have no display name."""
    if not isinstance(value, str) or len(value) > 998 or value.count("@") != 1:
        return ""
    if not bare:
        # Unfold header whitespace only. parseaddr also repairs some incomplete
        # addresses, but a repaired mailbox must never become a verified identity.
        value = re.sub(r"\r?\n(?=[ \t])", "", value).strip(" \t")
        if _UNSAFE.search(value) or "\r" in value or "\n" in value:
            return ""
        mailbox = parseaddr(value)[1]
        if value != mailbox and not value.endswith(f"<{mailbox}>"):
            return ""
        value = mailbox
    if not value.isascii() or not re.fullmatch(rf"{_DOT_ATOM}@[A-Za-z0-9.-]+", value):
        return ""
    try:
        validate_email(value)
    except ValidationError:
        return ""
    return value.lower()


def _ids(headers, name):
    values = headers.get_all(name, [])
    if not values:
        return ()
    ids = tuple(values[0].split())
    if (
        len(values) != 1
        or not 1 <= len(ids) <= 100
        or any(len(i) > 998 or not _MESSAGE_ID.fullmatch(i) for i in ids)
    ):
        raise ValueError
    return ids


def _automatic(headers, sender, return_path):
    return (
        return_path in ("", "<>")
        or headers.get("Return-Path", "").strip() == "<>"
        or sender.endswith("@" + settings.TICKET_MAIL_ADDRESS.rpartition("@")[2].lower())
        or sender.partition("@")[0] in {"postmaster", "mailer-daemon"}
        or any(value.strip().lower() != "no" for value in headers.get_all("Auto-Submitted", []))
        or any(
            value.strip().lower() in {"bulk", "list", "junk", "auto_reply"}
            for value in headers.get_all("Precedence", [])
        )
        or any(name in headers for name in ("X-Autoreply", "X-Autorespond", "X-Loop", "List-Id"))
        or headers.get_content_type() == "multipart/report"
    )


def routing_headers(raw, *, return_path=None):
    """Read the original header spelling before any MIME repair or decoding."""
    if len(raw.encode()) > TEXT_LIMIT or _UNSAFE.search(raw):
        raise ValueError
    headers = HeaderParser().parsestr(raw)
    if (
        headers.defects
        or headers.get_payload()
        or any(
            len(headers.get_all(name, [])) > 1
            for name in ("From", "To", "Sender", "Reply-To", "Subject")
        )
    ):
        raise ValueError
    sender = address(headers.get("From"))
    message_ids = _ids(headers, "Message-ID")
    if _automatic(headers, sender, return_path):
        return headers, ParsedMail(
            sender=sender,
            message_id=message_ids[0] if len(message_ids) == 1 else "",
            issue="automatic",
        )
    recipient = address(headers.get("To"))
    if not sender or not recipient or len(message_ids) != 1:
        raise ValueError
    return headers, ParsedMail(
        sender=sender,
        recipient=recipient,
        message_id=message_ids[0],
        in_reply_to=_ids(headers, "In-Reply-To"),
        references=_ids(headers, "References"),
    )


def _routing(fields):
    envelope = fields.get("envelope", "")
    if "email" in fields or len(envelope) > 4096:
        raise ValueError
    envelope = json.loads(envelope, object_pairs_hook=_unique)
    if (
        not isinstance(envelope, dict)
        or not isinstance(envelope.get("to"), list)
        or len(envelope["to"]) != 1
    ):
        raise ValueError
    return_path = envelope.get("from")
    headers, message = routing_headers(fields.get("headers", ""), return_path=return_path)
    if message.issue:
        return message
    if not (
        message.recipient == address(envelope["to"][0], bare=True) == address(fields.get("to"))
    ):
        raise ValueError
    sender = message.sender
    domain = sender.partition("@")[2]
    verified = (
        sender == address(fields.get("from")) == address(return_path, bare=True)
        and all(address(headers.get(name, sender)) == sender for name in ("Sender", "Reply-To"))
        and fields.get("SPF", "").strip().lower() == "pass"
        and re.fullmatch(
            r"\{\s*@" + re.escape(domain) + r"\s*:\s*pass\s*\}",
            fields.get("dkim", "").strip().lower(),
        )
        is not None
    )
    return replace(message, verified=verified)


def _files(fields, uploads):
    count = len(uploads)
    # Metadata cannot establish type or safety, but it can reveal a lost part.
    if fields.get("attachment-info"):
        if len(fields["attachment-info"]) > TEXT_LIMIT:
            raise ValueError
        info = json.loads(fields["attachment-info"], object_pairs_hook=_unique)
        if not isinstance(info, dict) or set(info) != set(uploads):
            raise ValueError
    if (
        any(re.fullmatch(r"attachment[0-9]+", name) for name in fields)
        or fields.get("attachments", "0") != str(count)
        or count > limits.max_files()
        or set(uploads) != {f"attachment{i + 1}" for i in range(count)}
        or sum(upload.size for upload in uploads.values()) > limits.max_entry_bytes()
    ):
        raise ValueError
    return tuple(inspection.inspect_upload(upload) for upload in uploads.values())


def valid_text(subject, body):
    return not (
        len(subject) > 998
        or _UNSAFE.search(subject)
        or "\n" in subject
        or "\r" in subject
        or len(body.encode()) > TEXT_LIMIT
        or not body.strip()
        or _UNSAFE.search(body)
    )


def parse(fields, uploads):
    """Parse unique fields from an authenticated POST. Never retain a partial batch."""
    try:
        message = _routing(fields)
    except ValueError, RecursionError:
        return ParsedMail(issue="invalid_headers")
    if message.issue:
        return message
    subject = fields.get("subject", "")
    body = fields.get("text", "")
    if not valid_text(subject, body):
        return replace(message, issue="invalid_body")
    try:
        files = _files(fields, uploads)
    except ValidationError, ValueError, RecursionError:
        return replace(message, issue="invalid_attachment")
    return replace(message, subject=subject.strip(), body=body.strip(), files=files)
