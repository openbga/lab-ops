"""One durable delivery for a laboratory reply to a recorded contact.

The directory and policy are consulted both when recording and when sending. The outbox
never stores the address, reply, or message headers. A matching portal notice remains a
fallback if the contact route becomes unavailable.
"""

from uuid import uuid4

from django.db import connection
from django.db.models import Q

from clients.models import Client, ClientContact, ClientSite
from clients.services import DIRECTORY_LOCK
from desk import notifications, selectors, visibility
from desk.models import AuthorCapacity, RequestEntry, ServiceRequest
from jobs import outbox
from jobs.locks import share_lock
from jobs.models import Notice, NoticeStatus
from links.models import LinkAttachment
from request_forms.models import FieldValue, TemplateField
from taxonomy.models import RequestCategory

from . import policy, provider, threads
from .models import Delivery

TOPIC = "ticket_mail.reply"


def in_scope(contact, ticket):
    """The recorded contact serves this ticket's active organization and site."""
    if (
        not contact.is_active
        or contact.pk != ticket.contact_id
        or contact.client_id != ticket.client_id
        or not contact.client.is_active
    ):
        return False
    if (
        ticket.site_id
        and not ClientSite.objects.filter(
            pk=ticket.site_id, client_id=ticket.client_id, is_active=True
        ).exists()
    ):
        return False
    sites = set(contact.sites.values_list("pk", flat=True))
    return not sites or ticket.site_id in sites


def _recipient(ticket):
    from .intake import match_contact

    if not policy.eligible_categories().filter(pk=ticket.category_id).exists():
        return None
    email = ClientContact.objects.values_list("email", flat=True).get(pk=ticket.contact_id)
    address = provider.address(email, bare=True)
    if not address or address.endswith("@" + threads.domain()):
        return None
    contact = match_contact(address)
    if contact and in_scope(contact, ticket):
        return contact
    return None


def _allow_text(mailbox, ticket, *, sending=False):
    if not mailbox.text_categories.filter(pk=ticket.category_id).exists():
        return False
    # Never load the field values. Even a former person link or an answer marked only
    # at capture precludes copying text. Current field definitions may change separately.
    if LinkAttachment.objects.filter(request=ticket, is_person=True).exists():
        return False
    values = FieldValue.objects.filter(filled_form__request=ticket)
    if sending:
        share_lock(TemplateField, values.values_list("field_id", flat=True), nowait=True)
    return not values.filter(
        Q(holds_patient_information=True) | Q(field__holds_patient_information=True)
    ).exists()


def record(ticket, entry, portal_ids):
    """Called under the ticket lock, after the ordinary portal notices were recorded."""
    if not ticket.contact_id:
        return
    mailbox = policy.active()
    if not mailbox or Delivery.objects.filter(entry=entry).exists():
        return
    contact = _recipient(ticket)
    if not contact:
        return
    notice = outbox.record(
        recipient=mailbox.actor,
        topic=TOPIC,
        object_id=ticket.pk,
        reference=ticket.number,
        events=["reply"],
        data={
            "site": ticket.site_id,
            "category": ticket.category_id,
            "text": _allow_text(mailbox, ticket),
            "portal": portal_ids,
        },
    )
    Delivery.objects.create(
        entry=entry,
        contact=contact,
        contact_revision=contact.revision,
        address_digest=threads.address_digest(contact.email),
        message_id=f"<{uuid4().hex}@{threads.domain()}>",
        notice=notice,
    )
    outbox.send_after_commit([notice.pk], before=portal_ids)


def covers(email, entries):
    """A portal attempt waits for a matching contact delivery, even on another worker."""
    if not entries:
        return False
    states = set(
        Delivery.objects.filter(
            entry_id__in=entries, address_digest=threads.address_digest(email)
        ).values_list("notice__status", flat=True)
    )
    if NoticeStatus.SENT in states:
        return True
    if NoticeStatus.WAITING in states:
        raise outbox.BusyRecipient
    return False


def _event(notice, contact):
    """Keep the normal precedence of a coalesced portal status or approval notice."""
    for portal in Notice.objects.filter(
        pk__in=notice.data["portal"], recipient__email__iexact=contact.email
    ).exclude(events=["reply"]):
        ticket, user, _ = notifications.hold_ticket_notice(portal, "portal")
        if ticket and user.email.casefold() == contact.email.casefold():
            event = notifications.portal_event(ticket, user, set(portal.events))
            if event:
                return event
    return "reply"


def prepare(notice):
    """Recheck the destination and visibility under shared locks until the send commits."""
    mailbox = policy.hold()
    if not mailbox or notice.recipient_id != mailbox.actor_id:
        return None
    delivery = Delivery.objects.get(notice=notice)
    if not share_lock(ServiceRequest, [notice.object_id]):
        return None
    ticket = selectors.contact_ticket(
        ticket_id=notice.object_id, contact_id=delivery.contact_id, site_id=notice.data["site"]
    ).first()
    if ticket is None:
        return None
    # Writers take the directory lock before adding or renaming contacts. Do not wait
    # while holding a ticket, and allow independent senders to read concurrently.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock_shared(%s, %s)", DIRECTORY_LOCK)
        if not cursor.fetchone()[0]:
            raise outbox.BusyRecipient
    share_lock(Client, [ticket.client_id], nowait=True)
    share_lock(ClientContact, [ticket.contact_id], nowait=True)
    share_lock(ClientSite, [ticket.site_id], nowait=True)
    share_lock(RequestCategory, [ticket.category_id], nowait=True)
    share_lock(RequestCategory, [ticket.category.parent_id], nowait=True)
    contact = _recipient(ticket)
    if (
        not contact
        or delivery.contact_revision != contact.revision
        or delivery.address_digest != threads.address_digest(contact.email)
    ):
        return None
    share_lock(RequestEntry, [delivery.entry_id], nowait=True)
    entries = visibility.client_visible(
        RequestEntry.objects.filter(
            pk=delivery.entry_id, request=ticket, author_capacity=AuthorCapacity.LABORATORY
        )
    )
    if not entries.exists():
        return None
    event = _event(notice, contact)
    context = notifications.notice_context(
        number=ticket.number,
        event=event,
        url=notifications.sign_in_url(
            notifications.request_path(ticket.number, ticket.pk, portal=True)
        ),
        laboratory=notifications.lab_name(),
    )
    subject, body = notifications.render_notice(context)
    if (
        notice.data["text"]
        and notice.data["category"] == ticket.category_id
        and _allow_text(mailbox, ticket, sending=True)
    ):
        text = entries.values_list("body", flat=True).get()
        body = (
            f"Ticket {ticket.number}\n\n{context['event_phrase']}\n\n{text}\n\n"
            f"Sign in to read the ticket:\n{context['sign_in_url']}\n\n{context['lab_name']}\n"
        )
    return outbox.Prepared(
        to=contact.email,
        subject=subject,
        body=body,
        event=event,
        message_id=delivery.message_id,
        reply_to=threads.reply_address(delivery),
    )
