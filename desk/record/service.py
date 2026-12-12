"""Prepare and audit a single ticket record under ordinary staff access."""

from hashlib import file_digest

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.template.loader import render_to_string
from django.utils import timezone

from accounts.acting import holding
from accounts.roles import require_capability
from core import access, reveal_confirmation
from core.audit import record_event
from core.models import AccessKind
from desk.fulfilment import staff_fulfilment
from desk.models import ServiceRequest
from desk.services import locked_staff_request, settle
from jobs.actor import is_system_account
from jobs.locks import share_lock
from pickups.outcomes import staff_pickup
from request_forms.models import RequestTemplate

from .answers import read_answers
from .conversation import read_conversation
from .errors import ConfirmationRequired, ExportUnavailable
from .files import file_list, write_archive


def _lock_ticket(actor, pk, expected_revision):
    if actor is None or not actor.is_active or is_system_account(actor):
        raise PermissionDenied
    try:
        ticket, actor = locked_staff_request(actor, pk)
        # Follow the ticket form history lock order. A recategorized ticket
        # can have a different category from the template it was filed under.
        if filled := getattr(ticket, "filled_form", None):
            share_lock(RequestTemplate, [filled.template_id])
        actor = settle(actor, ticket, hold_category=True)
    except ServiceRequest.DoesNotExist:
        raise Http404 from None
    if ticket.revision != expected_revision:
        raise ExportUnavailable("The ticket changed. Review it before exporting again.")
    return ticket, actor


def _note_access(request, ticket, answers, conversation, included):
    access.note(request, AccessKind.TICKET, ticket_id=ticket.pk)
    if answers.history is not None:
        access.note(request, AccessKind.FORM_DETAILS, ticket_id=ticket.pk)
    if conversation.audit is not None:
        access.note(request, AccessKind.HISTORY, ticket_id=ticket.pk)
    for kind, targets in (
        (AccessKind.PATIENT_ANSWER, answers.patient_targets),
        (AccessKind.PERSON_KEY, answers.key_targets),
        (AccessKind.FILE, included),
    ):
        for target in targets:
            access.note(request, kind, ticket_id=ticket.pk, target=target)


def export_record(
    request, pk, output, *, archive: bool, include_patient: bool, expected_revision: int
):
    """Write a fresh private temporary file. The caller discards it on any exception."""
    with transaction.atomic(), holding(request.user) as actor:
        ticket, actor = _lock_ticket(actor, pk, expected_revision)
        if include_patient:
            require_capability(actor, "view_patient_information")
            if not reveal_confirmation.may_reveal(request):
                raise ConfirmationRequired

        # Capture the history before this export writes any reveal events.
        exported_at = timezone.now()
        conversation = read_conversation(actor, ticket, request=request)
        answers = read_answers(actor, ticket, include_patient=include_patient)
        files = file_list(actor, ticket)
        report = render_to_string(
            "desk/record/report.html",
            {
                "ticket": ticket,
                "archive": archive,
                "exported_by": actor,
                "exported_at": exported_at,
                "include_patient": include_patient,
                "answers": answers,
                "pickup": staff_pickup(actor=actor, ticket=ticket, history=True),
                "fulfilment": staff_fulfilment(actor=actor, request=ticket),
                "conversation": conversation,
                "files": files,
            },
            request=request,
        ).encode("utf-8")
        if archive:
            included = write_archive(output, actor, ticket, report, files)
        else:
            output.write(report)
            included = ()

        output.seek(0)
        checksum = file_digest(output, "sha256").hexdigest()
        output.seek(0)
        record_event(
            actor=actor,
            obj=ticket,
            action="request.record_exported",
            after={
                "format": "zip" if archive else "html",
                "sha256": checksum,
                "revision": ticket.revision,
                "include_patient": include_patient,
                "entry_count": len(conversation.entries),
                "listed_file_count": len(files),
                "file_count": len(included),
                "patient_answer_count": len(answers.patient_targets),
                "person_key_count": len(answers.key_targets),
            },
        )

    _note_access(request, ticket, answers, conversation, included)
    return ticket.number
