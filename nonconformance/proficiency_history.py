"""Attributed event revisions and retained sign-offs for proficiency testing."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history, signoffs
from core.models import AuditEvent

from . import proficiency, proficiency_signing


def _authorize(actor, pk):
    event = get_object_or_404(history.locked(proficiency.staff_events(actor)), pk=pk)
    proficiency.current_staff(actor)
    return history.Subject(
        event, event.number, reverse("nonconformance:proficiency-detail", args=(pk,))
    )


def _fields(event):
    outcome = None
    if event.acceptable is not None:
        outcome = "Acceptable" if event.acceptable else "Unacceptable"
    return {
        "Event number": event.number,
        "Program": event.program,
        "External reference": event.reference,
        "Due date": event.due_on,
        "Performing laboratory ID": event.laboratory_id,
        "Analyst ID": event.analyst_id,
        "Director ID": event.director_id,
        "Created": event.created_at,
        "Created by ID": event.created_by_id,
        "Status": event.status,
        "Analyst signature ID": event.analyst_sign_off_id,
        "Director signature ID": event.director_sign_off_id,
        "Score (supplied)": event.score,
        "Outcome": outcome,
        "Evaluation": event.evaluation,
        "Evaluated": event.evaluated_at,
        "Evaluated by ID": event.evaluated_by_id,
        "Nonconformance": event.nonconformance.number if event.nonconformance_id else None,
    }


def _events(event):
    return AuditEvent.objects.filter(
        object_type=event._meta.label_lower,
        object_id=str(event.pk),
        action__startswith="proficiency.",
    )


def _signatures(event):
    return signoffs.for_record(event._meta.label_lower, event.pk)


ADAPTERS = {
    "proficiency": history.Adapter(
        "Proficiency testing event",
        _authorize,
        _fields,
        _events,
        signatures=_signatures,
        signature_intact=proficiency_signing.signature_intact,
    )
}
