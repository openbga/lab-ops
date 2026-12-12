"""Accept a signed provider delivery once. A failed reply never becomes a new ticket."""

import hashlib
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from attachments import scanning
from attachments.inspection import inspect_bytes
from clients.models import ClientContact, ClientSite
from clients.services import hold_directory
from core.audit import record_event
from desk import mail
from desk.models import AuthorCapacity, RequestEntry, ServiceRequest, Status
from desk.visibility import client_visible
from jobs.models import NoticeStatus
from routing.engine import Busy
from taxonomy.models import RequestCategory

from . import outbound, policy, threads
from .models import Delivery, HeldFile, HeldMessage, Receipt

RECEIPT_GATE = 19579
HOLD_REASONS = {
    "oversized": "The message exceeded the size limit and was left in the mailbox.",
    "invalid_attachment": "An attachment failed inspection.",
    "invalid_body": "The message has no usable plain text.",
    "invalid_headers": "The message headers are missing or invalid.",
    "invalid_thread": "The reply could not be matched to an available ticket.",
    "unknown_contact": "The sender could not be matched to one active contact.",
    "unavailable_site": "The contact does not have a clear site for this ticket.",
    "unavailable_category": "There is no available category for new tickets by email.",
    "invalid_subject": "The subject is missing or too long for a new ticket.",
    "unverified_sender": "The sender needs independent verification.",
    "delivery_refused": "The ticket could not accept this message.",
}


def match_contact(email):
    """An address must identify one contact. Even an inactive duplicate can be reactivated."""
    if not email:
        return None
    matches = list(
        ClientContact.objects.filter(email__iexact=email)
        .select_related("client")
        .order_by("pk")[:2]
    )
    if len(matches) != 1:
        return None
    contact = matches[0]
    return contact if contact.is_active and contact.client.is_active else None


def _fingerprint(message, raw_digest):
    if message.message_id and message.sender:
        key = f"mail\0{message.sender.casefold()}\0{message.message_id}"
    else:
        key = f"malformed\0{raw_digest}"
    return hashlib.sha256(key.encode()).hexdigest()


def _previous(fingerprint):
    # Serialize the first insert too. Compare the full digest even if advisory keys collide.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, hashtext(%s))", [RECEIPT_GATE, fingerprint]
        )
    return Receipt.objects.filter(fingerprint=fingerprint).first()


@dataclass(frozen=True)
class _Target:
    contact: ClientContact
    site: ClientSite | None
    category: RequestCategory | None
    delivery: Delivery | None = None


class _Hold(Exception):
    """A fixed reason code, never the provider's or the ticket writer's error text."""


def _visible(delivery):
    return (
        client_visible(RequestEntry.objects)
        .filter(pk=delivery.entry_id, author_capacity=AuthorCapacity.LABORATORY)
        .exists()
    )


def _target(mailbox, message, delivery):
    # Directory writers take this lock before adding contacts or changing email addresses.
    # The ticket writer holds the actual client, site and contact and checks their currency.
    hold_directory()
    contact = match_contact(message.sender)
    if contact is None:
        raise _Hold("unknown_contact")
    if delivery is not None:
        ticket = delivery.entry.request
        if (
            delivery.contact_id != contact.pk
            or delivery.contact_revision != contact.revision
            or delivery.address_digest != threads.address_digest(contact.email)
            or delivery.notice.data.get("site") != ticket.site_id
            or ticket.status == Status.CLOSED
            or not _visible(delivery)
            or not outbound.in_scope(contact, ticket)
            or not policy.eligible_categories().filter(pk=ticket.category_id).exists()
        ):
            raise _Hold("invalid_thread")
        return _Target(contact, ticket.site, None, delivery)

    max_length = ServiceRequest._meta.get_field("subject").max_length
    if not 0 < len(message.subject.strip()) <= max_length:
        raise _Hold("invalid_subject")
    if not policy.eligible_categories(intake=True).filter(pk=mailbox.category_id).exists():
        raise _Hold("unavailable_category")
    try:
        site = contact_site(contact)
    except ValidationError as error:
        raise _Hold("unavailable_site") from error
    return _Target(contact, site, mailbox.category)


def contact_site(contact):
    """For a new ticket only, no site means the whole organization. Never guess among sites."""
    sites = list(contact.sites.order_by("pk")[:2])
    if len(sites) > 1 or (
        sites and (sites[0].client_id != contact.client_id or not sites[0].is_active)
    ):
        raise ValidationError(HOLD_REASONS["unavailable_site"])
    return sites[0] if sites else None


@transaction.atomic
def _deliver(mailbox, message, target, files):
    # A business refusal rolls back the entire attempted write before we record the hold.
    delivery = target.delivery
    ticket = mail.deliver(
        actor=mailbox.actor,
        contact=target.contact,
        site=target.site,
        category=target.category,
        ticket_id=delivery.entry.request_id if delivery else None,
        subject=message.subject,
        body=message.body,
        files=files,
    )
    # A withdrawal may have committed while the writer waited for the ticket lock.
    if delivery is not None and not _visible(delivery):
        raise _Hold("invalid_thread")
    return ticket


def _receipt(mailbox, fingerprint, outcome, reason="", ticket=None):
    receipt = Receipt.objects.create(
        fingerprint=fingerprint, outcome=outcome, reason=reason, ticket=ticket
    )
    record_event(
        actor=mailbox.actor,
        action="ticket_mail.received",
        obj=receipt,
        after={"outcome": outcome, "reason": reason},
    )
    return receipt


def _hold(mailbox, fingerprint, message, reason, target=None):
    receipt = _receipt(mailbox, fingerprint, "held", reason)
    held = HeldMessage.objects.create(
        receipt=receipt,
        sender=message.sender,
        subject=message.subject,
        body=message.body if not message.issue else "",
        verified=message.verified,
        can_release=target is not None,
        contact=target.contact if target else None,
        contact_revision=target.contact.revision if target else None,
        site=target.site if target else None,
        category=target.category if target else None,
        thread_reference=target.delivery.reference if target and target.delivery else None,
    )
    if target:
        files = HeldFile.objects.bulk_create(
            [HeldFile(message=held, name=file.name, content=file.data) for file in message.files]
        )
        for file in files:
            scanning.register(file)
    return receipt


@transaction.atomic
def receive(message, *, raw_digest, expected_revision=None):
    """Consume a message only while the originating route and policy are still active."""
    mailbox = policy.hold()
    if mailbox is None or (expected_revision is not None and mailbox.revision != expected_revision):
        return None
    fingerprint = _fingerprint(message, raw_digest)
    previous = _previous(fingerprint)
    if previous is not None:
        return previous
    if message.issue == "automatic":
        return _receipt(mailbox, fingerprint, "ignored", "automatic")
    if message.issue or not message.message_id or not message.sender:
        reason = message.issue if message.issue in HOLD_REASONS else "invalid_headers"
        return _hold(mailbox, fingerprint, message, reason)
    if not message.body.strip():
        return _hold(mailbox, fingerprint, message, "invalid_body")
    try:
        target = _target(mailbox, message, threads.resolve(message))
        if not message.verified:
            return _hold(mailbox, fingerprint, message, "unverified_sender", target)
        ticket = _deliver(mailbox, message, target, message.files)
    except threads.ThreadError:
        return _hold(mailbox, fingerprint, message, "invalid_thread")
    except _Hold as refusal:
        return _hold(mailbox, fingerprint, message, refusal.args[0])
    except Busy:
        raise
    except PermissionDenied, ValidationError:
        return _hold(mailbox, fingerprint, message, "delivery_refused")
    return _receipt(mailbox, fingerprint, "delivered", ticket=ticket)


def _release(mailbox, held):
    """Called only inside a reviewer decision. Recheck the original destination and files."""
    refused = ValidationError("This message cannot be released to a ticket.")
    if not held.can_release or held.receipt.reason != "unverified_sender":
        raise refused
    delivery = None
    if held.thread_reference is not None:
        delivery = Delivery.objects.filter(
            reference=held.thread_reference, notice__status=NoticeStatus.SENT
        ).first()
        if delivery is None:
            raise refused
    try:
        target = _target(mailbox, held, delivery)
        if (
            target.contact != held.contact
            or target.contact.revision != held.contact_revision
            or target.site != held.site
            or target.category != held.category
        ):
            raise refused
        files = []
        for file in held.files.order_by("pk"):
            data = bytes(file.content)
            scanning.require_available(file, data)
            files.append(inspect_bytes(file.name, data))
        return _deliver(mailbox, held, target, files)
    except Busy:
        raise ValidationError("Ticket routing is busy. Try releasing this message again.") from None
    except scanning.FileHeld as exc:
        raise ValidationError(
            "A file is unavailable. Review the file scans before release."
        ) from exc
    except _Hold, PermissionDenied, ValidationError:
        raise refused from None
