"""Retention metadata follows ordinary privacy and audit review access."""

from django.db.models import DateTimeField, Exists, Func, OuterRef, Subquery
from django.shortcuts import get_object_or_404
from django.urls import reverse

from audit_review.models import Source as AuditSource
from audit_review.permissions import may_review, require_reviewer
from audit_review.sources import ReviewScope, records_for
from privacy import incident_selectors, selectors
from privacy.models import Disclosure, IncidentRevision, PrivacyRequest, Verification
from privacy.permissions import can_work
from retention.catalog import Source, day


def _requests(actor):
    # A request has one permanent ticket and one new row for each step or correction.
    history = PrivacyRequest.objects.filter(ticket_id=OuterRef("pk")).order_by("-revision")
    return (
        selectors.tickets(actor)
        .filter(Exists(history))
        .only("number")
        .annotate(retained_on=Subquery(history.values("notified_on")[:1]))
    )


def _incidents(actor):
    history = IncidentRevision.objects.filter(incident_id=OuterRef("pk")).order_by("-revision")
    return (
        incident_selectors.incidents(actor)
        .only("ticket_id")
        .annotate(retained_on=day(Subquery(history.values("created_at")[:1])))
    )


class _LastRecording(Func):
    """One permanent hold on the first entry, dated through its latest correction.

    Each successor names its immediate predecessor only. Follow the unique replaces
    index from this authorized root, staying on the same ticket at every step.
    """

    output_field = DateTimeField()
    template = """(
        WITH RECURSIVE entries(id, ticket_id, created_at) AS (
            SELECT %(expressions)s
            UNION
            SELECT next.id, next.ticket_id, next.created_at
            FROM %(table)s next JOIN entries prior
              ON next.replaces_id = prior.id AND next.ticket_id = prior.ticket_id
        )
        SELECT MAX(created_at) FROM entries
    )"""

    def __init__(self, model):
        super().__init__("pk", "ticket_id", "created_at", table=model._meta.db_table)


def _entries(actor, model):
    return (
        model.objects.filter(ticket__in=selectors.tickets(actor), replaces=None)
        .only("ticket_id")
        .annotate(retained_on=day(_LastRecording(model)))
    )


def _lock_ticket(actor, row):
    if row.ticket_id is not None:
        get_object_or_404(
            selectors.tickets(actor).select_for_update(of=("self",)).only("pk"), pk=row.ticket_id
        )


def _lock_incident(actor, row):
    # Match incident_services.record_incident's lock order for a linked incident.
    if row.ticket_id is not None:
        get_object_or_404(incident_selectors.incidents(actor).select_for_update(), pk=row.pk)
        _lock_ticket(actor, row)


def _audit(source, label, reference):
    def records(actor):
        require_reviewer(actor)
        return (
            records_for(source, ReviewScope(actor))
            .select_related(None)
            .only("pk")
            .annotate(retained_on=day("occurred_at"))
        )

    return Source(
        source.value.replace("_", "-"),
        "audit",
        label,
        "Occurred on",
        records,
        lambda row: f"{reference} {row.pk}",
        allowed=may_review,
    )


SOURCES = (
    Source(
        "privacy-requests",
        "privacy",
        "Privacy requests",
        "Person notified on",
        _requests,
        str,
        lambda row: reverse("privacy:request-detail", args=[row.pk]),
        module="privacy",
        allowed=can_work,
        number_field="number",
    ),
    Source(
        "incidents",
        "privacy",
        "Incidents",
        "Last recorded on",
        _incidents,
        lambda row: row.number,
        lambda row: reverse("privacy:incident-detail", args=[row.pk]),
        module="privacy",
        allowed=can_work,
        lock=_lock_incident,
    ),
    Source(
        "disclosures",
        "privacy",
        "Disclosures",
        "Last recorded on",
        lambda actor: _entries(actor, Disclosure),
        lambda row: f"Disclosure {row.pk}",
        lambda row: reverse("privacy:disclosure-ticket", args=[row.ticket_id]),
        module="privacy",
        allowed=can_work,
        lock=_lock_ticket,
    ),
    Source(
        "verifications",
        "privacy",
        "Identity and authority checks",
        "Last recorded on",
        lambda actor: _entries(actor, Verification),
        lambda row: f"Check {row.pk}",
        lambda row: reverse("privacy:request-detail", args=[row.ticket_id]),
        module="privacy",
        allowed=can_work,
        lock=_lock_ticket,
    ),
    _audit(AuditSource.CHANGES, "Changes", "Change"),
    _audit(AuditSource.ACCESS, "Access records", "Access record"),
    _audit(AuditSource.SIGN_INS, "Sign-ins", "Sign-in"),
    _audit(AuditSource.ASSISTANTS, "Assistant activity", "Assistant event"),
    _audit(AuditSource.INBOUND, "Inbound API activity", "API event"),
    _audit(AuditSource.USES, "Workspace use", "Workspace use"),
)
