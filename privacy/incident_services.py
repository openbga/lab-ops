"""A change appends one revision under the incident lock, including all its references."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.roles import require_role
from core import modules
from core.audit import record_event
from desk.services import locked_staff_request, settle
from jobs.locks import share_lock
from links.models import ExternalSystem
from nonconformance.capa_selectors import staff_capas
from nonconformance.selectors import staff_nonconformances

from . import incident_selectors as selectors
from .incident_models import FACTORS, NOTICE_DATES, Incident, IncidentRecord, IncidentRevision
from .permissions import lock_worker

DETAILS = (
    "description",
    "discovered_on",
    "discovery",
    "containment",
    "contained_on",
    "mitigation",
    "mitigated_on",
    "outcome",
    *FACTORS,
    "conclusion",
    *NOTICE_DATES,
)
STALE = "This record changed. Reload and check the latest details."


def _quality(row, previous, number):
    # A hidden field cannot clear a link when the independent quality module is off.
    if number is None:
        if previous:
            row.nonconformance_id = previous.nonconformance_id
            row.capa_id = previous.capa_id
        return
    modules.lock_enabled("nonconformance")
    if not number:
        return
    number = number.strip().upper()
    row.nonconformance = staff_nonconformances(row.actor).filter(number=number).first()
    if not row.nonconformance:
        row.capa = staff_capas(row.actor).filter(number=number).first()
    if not row.nonconformance and not row.capa:
        raise ValidationError({"quality": "Enter an existing nonconformance or CAPA number."})


def _assessment(row, previous):
    if not row.conclusion:
        return
    if previous and all(
        getattr(previous, key) == getattr(row, key) for key in (*FACTORS, "conclusion")
    ):
        row.assessed_by_id = previous.assessed_by_id
        row.assessed_at = previous.assessed_at
        if row.discovered_on and row.discovered_on > timezone.localdate(row.assessed_at):
            raise ValidationError({"discovered_on": "Discovery cannot follow the assessment."})
    else:
        row.assessed_by = row.actor
        row.assessed_at = timezone.now()


def _references(ticket, previous, system_ids, attachment_ids):
    share_lock(ExternalSystem, system_ids)
    if selectors.systems(previous).filter(pk__in=system_ids).count() != len(system_ids):
        raise ValidationError({"systems": "Choose an available system."})
    choices = selectors.attachments(ticket, previous)
    if choices.filter(pk__in=attachment_ids).count() != len(attachment_ids):
        raise ValidationError({"attachments": "Choose a record on this ticket."})


@transaction.atomic
def record_incident(
    *,
    actor,
    details,
    incident_id=None,
    expected_revision=0,
    ticket_id=None,
    ticket_revision=None,
    system_ids=(),
    attachment_ids=(),
    quality=None,
    reason="",
):
    """Create with an optional ticket, or supply the incident and revision being changed.

    A ticket chosen by number at creation has no prior reading. A form opened from a
    ticket, or updating a ticket-linked incident, also carries that ticket's revision.
    """
    actor = lock_worker(actor)
    require_role(actor, "supervisor")
    previous = None
    if incident_id is not None:
        incident = selectors.incidents(actor).select_for_update().get(pk=incident_id)
        previous = incident.revisions.latest("revision")
        if ticket_id != incident.ticket_id or expected_revision != previous.revision:
            raise ValidationError(STALE)
        if not reason.strip():
            raise ValidationError({"reason": "Give a reason for the change."})
    elif expected_revision or reason:
        raise ValidationError(STALE)
    else:
        incident = Incident(ticket_id=ticket_id)

    ticket = None
    if ticket_id is not None:
        ticket, actor = locked_staff_request(actor, ticket_id)
        if (previous or ticket_revision is not None) and ticket.revision != ticket_revision:
            raise ValidationError(STALE)
    elif not selectors.may_record_standalone(actor):
        raise PermissionDenied

    system_ids, attachment_ids = set(system_ids), set(attachment_ids)
    row = IncidentRevision(
        incident=incident, actor=actor, reason=reason.strip(), revision=expected_revision + 1
    )
    for key in DETAILS:
        if key in details:
            value = details[key]
            if key.endswith("_on") and value is not None and type(value) is not date:
                raise ValidationError({key: "Enter a calendar date."})
            if isinstance(value, str):
                value = value.strip().replace("\r\n", "\n")
            setattr(row, key, value)
    _quality(row, previous, quality)
    _references(ticket, previous, system_ids, attachment_ids)
    row.actor = selectors.supervisor(settle(actor, ticket) if ticket else actor)
    if previous:
        unchanged = all(
            getattr(previous, key) == getattr(row, key)
            for key in (*DETAILS, "nonconformance_id", "capa_id")
        )
        refs = {(pk, None) for pk in system_ids} | {(None, pk) for pk in attachment_ids}
        if unchanged and refs == set(previous.records.values_list("system_id", "attachment_id")):
            raise ValidationError("Change at least one detail before saving.")
    else:
        incident.save(force_insert=True)
        row.incident = incident
    _assessment(row, previous)
    # A retained link must not reread the quality record while its module is off.
    row.full_clean(exclude=["nonconformance", "capa"] if quality is None else None)
    row.save(force_insert=True)
    IncidentRecord.objects.bulk_create(
        [IncidentRecord(revision=row, system_id=pk) for pk in sorted(system_ids)]
        + [IncidentRecord(revision=row, attachment_id=pk) for pk in sorted(attachment_ids)]
    )
    record_event(
        actor=row.actor,
        action="privacy.incident_changed" if previous else "privacy.incident_created",
        obj=incident,
        after={"revision": row.revision},
    )
    return row
