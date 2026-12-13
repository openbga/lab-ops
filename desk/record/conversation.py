"""Ticket conversation and supervisor history for a single staff record."""

from dataclasses import dataclass

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from attachments.models import Attachment
from core.models import AuditEvent
from desk.duplicate_links import duplicate_links, visible_entries, visible_history
from desk.following import describe_mentions
from desk.fulfilment import describe_supplies
from desk.models import RequestEntry
from desk.permissions import is_supervisor
from desk.selectors import staff_requests
from desk.services import ENTRY_STATUSES
from desk.timeline import audit_changes, describe
from desk.visibility import with_assistant_names


@dataclass(frozen=True)
class Conversation:
    entries: list[RequestEntry]
    audit: list[AuditEvent] | None
    show_pending_handovers: bool


def read_conversation(actor, ticket, *, request):
    """Read oldest first while the export holds the actor and authorized ticket."""
    ordinary = staff_requests(actor)
    if not ordinary.filter(pk=ticket.pk).exists():
        raise PermissionDenied
    continuing, duplicates = duplicate_links(ticket, ordinary)
    entries = visible_entries(
        with_assistant_names(ticket.entries)
        .select_related("author", "withdrawn_by", "shift_handover__ending__actor")
        .order_by("created_at", "pk"),
        duplicates,
    )
    describe_mentions(actor, ticket, entries)
    audit = None
    if is_supervisor(actor):
        audit = ticket_history(ticket, continuing, duplicates, request=request)
    show_pending_handovers = (
        ticket.status in ENTRY_STATUSES and ticket.team.memberships.filter(user=actor).exists()
    )
    return Conversation(describe(entries), audit, show_pending_handovers)


def ticket_history(request_obj, continuing, duplicates, *, request):
    """Both supervisor views use the same object scope and operational changes."""
    objects = Q(object_type="desk.servicerequest", object_id=str(request_obj.pk))
    entry_ids = [str(pk) for pk in request_obj.entries.values_list("pk", flat=True)]
    objects |= Q(object_type="desk.requestentry", object_id__in=entry_ids)
    if review := getattr(request_obj, "complaint_review", None):
        objects |= Q(object_type="desk.complaintreview", object_id=str(review.pk))
    try:
        attachment = apps.get_model("links", "LinkAttachment")
    except LookupError:
        attachment = None
    if attachment is not None and any(f.name == "request" for f in attachment._meta.fields):
        ids = attachment.objects.filter(request=request_obj).values_list("pk", flat=True)
        objects |= Q(
            object_type=attachment._meta.label_lower, object_id__in=[str(pk) for pk in ids]
        )
    file_ids = Attachment.objects.filter(request=request_obj).values_list("pk", flat=True)
    objects |= Q(object_type="attachments.attachment", object_id__in=[str(pk) for pk in file_ids])
    # An accounting export is recorded against a ticket link. Only Audit review
    # checks the additional permissions for these events.
    events = (
        AuditEvent.objects.filter(objects)
        .exclude(action__startswith="privacy.")
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    history = audit_changes(visible_history(events, continuing, duplicates), request=request)
    describe_supplies(actor=request.user, ticket=request_obj, history=history)
    return history
