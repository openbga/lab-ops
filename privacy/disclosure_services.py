"""Disclosure changes serialize on the ticket, as do changes to its links."""

from datetime import date

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from core.audit import record_event
from desk.services import settle
from links.models import LinkAttachment

from .disclosure_models import Disclosure
from .disclosure_selectors import accounting_rows
from .permissions import lock_ticket, require_worker


def _lock_person(actor, ticket, person_id, link_revision):
    # Ticket first, then its attachment and the link. The label can change on the
    # shared link independently of a ticket revision. Check who asks after waiting.
    person = (
        LinkAttachment.objects.filter(
            request=ticket, pk=person_id, is_person=True, link__is_person=True, removed_at=None
        )
        .select_related("link")
        .defer("link__identifier")
        .select_for_update()
        .first()
    )
    current = require_worker(settle(actor, ticket))
    if not person or person.link.revision != link_revision:
        raise ValidationError("The person link changed. Reload and check the person again.")
    return person, current


@transaction.atomic
def record_disclosure(
    *,
    actor,
    ticket_id,
    expected_revision,
    disclosed_on,
    recipient,
    description,
    address="",
    purpose="",
    request_reference="",
    person_id=None,
    link_revision=None,
    replaces_id=None,
    reason="",
):
    ticket, actor = lock_ticket(actor, ticket_id, expected_revision)
    person = None
    if person_id is not None:
        person, actor = _lock_person(actor, ticket, person_id, link_revision)
    if type(disclosed_on) is not date or disclosed_on > timezone.localdate():
        raise ValidationError(
            {"disclosed_on": "Choose the date of a disclosure that has happened."}
        )

    values = {
        "disclosed_on": disclosed_on,
        "person_id": person.pk if person else None,
        "recipient": recipient.strip(),
        "address": address.strip(),
        "description": description.strip(),
        "purpose": purpose.strip(),
        "request_reference": request_reference.strip(),
    }
    if not values["purpose"] and not values["request_reference"]:
        raise ValidationError({"purpose": "Enter the purpose or a reference to the request."})
    reason = reason.strip()
    if replaces_id is not None:
        if not reason:
            raise ValidationError({"reason": "Explain why you are correcting this disclosure."})
        previous = Disclosure.objects.filter(
            pk=replaces_id, ticket=ticket, replacement=None
        ).first()
        if not previous:
            raise ValidationError("Reload the ticket and check the latest disclosure.")
        if all(getattr(previous, field) == value for field, value in values.items()):
            raise ValidationError("Change at least one disclosure detail.")
    elif reason:
        raise ValidationError("Only a correction takes a reason.")

    row = Disclosure(ticket=ticket, actor=actor, replaces_id=replaces_id, reason=reason, **values)
    row.full_clean()
    row.save()
    record_event(
        actor=actor,
        action="privacy.disclosure_corrected" if replaces_id else "privacy.disclosure_recorded",
        obj=row,
    )
    return row


@transaction.atomic
def export_accounting(*, actor, ticket_id, expected_revision, person_id, link_revision, start, end):
    """Export one exact person link, across ordinary accessible tickets only."""
    ticket, actor = lock_ticket(actor, ticket_id, expected_revision)
    person, actor = _lock_person(actor, ticket, person_id, link_revision)
    if type(start) is not date or type(end) is not date or end < start:
        raise ValidationError({"end": "Choose a period ending on or after the start date."})
    rows = list(accounting_rows(actor, person.link_id, start, end))
    record_event(
        actor=actor, action="privacy.accounting_exported", obj=person, after={"rows": len(rows)}
    )
    return rows
