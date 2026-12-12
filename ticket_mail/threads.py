"""Thread references identify a delivery. Sender and ticket scope are checked separately."""

import re
from uuid import UUID

from django.conf import settings
from django.utils.crypto import constant_time_compare, salted_hmac

from jobs.models import NoticeStatus

from .models import Delivery


class ThreadError(ValueError):
    """Unknown or conflicting reply references. Never include a sender or header here."""


def address_digest(email):
    return salted_hmac(
        "ticket_mail.contact", email.strip().casefold(), algorithm="sha256"
    ).hexdigest()


def domain():
    return settings.TICKET_MAIL_ADDRESS.rsplit("@", 1)[1].lower()


def _signature(reference):
    # 96 bits keeps the full local part within 64 characters.
    payload = f"{reference}@{domain()}"
    return salted_hmac("ticket_mail.reply", payload, algorithm="sha256").hexdigest()[:24]


def reply_address(delivery):
    reference = delivery.reference.hex
    return f"reply+{reference}.{_signature(reference)}@{domain()}"


def _envelope(recipient):
    if recipient == settings.TICKET_MAIL_ADDRESS.lower():
        return None
    local, _, host = recipient.rpartition("@")
    match = re.fullmatch(r"reply\+([a-f0-9]{32})\.([a-f0-9]{24})", local)
    if not match or host != domain():
        raise ThreadError
    reference, signature = match.groups()
    if not constant_time_compare(_signature(reference), signature):
        raise ThreadError
    return UUID(hex=reference)


def resolve(message):
    """Prefer the direct parent, then newest known ancestor, then the signed envelope.

    External IDs can occur in a conversation. Every recognised ID and the signed address
    must agree on a ticket and its contact. An unrecognised reply never opens a ticket.
    """
    reference = _envelope(message.recipient.lower())
    ids = (*message.in_reply_to, *reversed(message.references))
    if not ids and reference is None:
        return None
    sent = (
        Delivery.objects.filter(notice__status=NoticeStatus.SENT)
        .select_related("entry", "notice")
        .only(
            "reference",
            "message_id",
            "contact_id",
            "contact_revision",
            "address_digest",
            "entry__request_id",
            "notice__data",
        )
    )
    known = sent.in_bulk(ids, field_name="message_id")
    matches = [known[mid] for mid in ids if mid in known]
    if reference is not None:
        routed = sent.filter(reference=reference).first()
        if routed is None:
            raise ThreadError
        matches.append(routed)
    threads = {
        (
            d.entry.request_id,
            d.contact_id,
            d.contact_revision,
            d.address_digest,
            d.notice.data.get("site"),
        )
        for d in matches
    }
    if len(threads) != 1:
        raise ThreadError
    return matches[0]
