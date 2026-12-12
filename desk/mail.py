"""Write a client message once ticket_mail has verified the sender and resolved its thread.

The inactive mailbox account never acquires a desk role or a portal grant. Its authority
comes only from the current mailbox, the verified contact and that contact's destination.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from attachments import services as attachments
from clients.services import hold_directory
from jobs.locks import share_lock
from locations.models import hold_locations, region_for_country
from taxonomy.models import RequestCategory
from ticket_mail import outbound, policy

from . import services
from .models import AuthorCapacity, Channel, EntryKind, ServiceRequest
from .selectors import contact_ticket


def _category(pk, *, intake):
    # A full row lock at intake also orders a new form's category FK check against the
    # no-forms check. A reply needs protection only against changes to the category.
    category = RequestCategory.objects.select_for_update(no_key=not intake).filter(pk=pk).first()
    if category is None or category.parent_id is None:
        raise PermissionDenied
    share_lock(RequestCategory, [category.parent_id])
    if not policy.eligible_categories(intake=intake).filter(pk=pk).exists():
        raise PermissionDenied
    return category


def _open(actor, contact, site, country, category, subject, body):
    from ticket_mail.intake import contact_site

    if contact_site(contact) != site:
        raise PermissionDenied
    hold_locations()
    region = region_for_country(country)
    team, _ = services._team_and_assignee(None, None, category)
    ticket = ServiceRequest(
        created_by=actor,
        channel=Channel.EMAIL,
        subject=subject,
        client=contact.client,
        contact=contact,
        site=site,
        category=category,
        priority=category.default_priority,
        country=country,
        region=region,
        team=team,
    )
    return services._open_ticket(
        ticket,
        creator=actor,
        first_entry_kind=EntryKind.REPLY,
        first_entry_body=body,
        capacity=AuthorCapacity.CLIENT,
    )


@transaction.atomic
def deliver(*, actor, contact, site, category, ticket_id, subject, body, files=()):
    """Append to the current locked ticket, or open one in the configured intake category.

    The caller holds the directory and the unique sender match until receipt or review
    commits. Recheck the exact match and scope here. A failed file check rolls back the
    entry, status, events, notices and clocks with it, even when the caller records a hold.
    """
    from ticket_mail.intake import match_contact

    mailbox = policy.hold()
    if mailbox is None or mailbox.actor_id != getattr(actor, "pk", None):
        raise PermissionDenied
    actor = mailbox.actor
    if not contact or not contact.email or not contact.client_id:
        raise PermissionDenied
    if "\x00" in body or "\x00" in subject:
        raise ValidationError("Invalid email text.")

    hold_directory()
    if ticket_id is None:
        if mailbox.category_id != getattr(category, "pk", None):
            raise PermissionDenied
        category = _category(mailbox.category_id, intake=True)
    else:
        ticket = (
            contact_ticket(
                ticket_id=ticket_id, contact_id=contact.pk, site_id=site.pk if site else None
            )
            .filter(client_id=contact.client_id)
            .select_for_update(of=("self",))
            .first()
        )
        if ticket is None:
            raise PermissionDenied
        _category(ticket.category_id, intake=False)

    country = services._intake_country(contact.client, site, contact, "")
    current = match_contact(contact.email)
    if current != contact or current.revision != contact.revision or current.email != contact.email:
        raise PermissionDenied
    if ticket_id is None:
        ticket = _open(actor, current, site, country, category, subject, body)
        if files:
            attachments.attach_to_new_request(actor, ticket, files)
    else:
        if not outbound.in_scope(current, ticket):
            raise PermissionDenied
        entry = services._client_reply(ticket, actor, body)
        attachments._attach(actor, entry, files)
    return ticket
