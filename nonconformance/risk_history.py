"""Each revision captures the assignment and its latest decision, including retirement."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history
from core.models import AuditEvent

from . import risks


def _subject(actor, pk):
    risk = get_object_or_404(history.locked(risks.staff_risks(actor)), pk=pk)
    return history.Subject(risk, risk.number, reverse("nonconformance:risk-detail", args=(pk,)))


def _fields(risk):
    review = risk.reviews.first()
    return {
        "Risk": risk.description,
        "Action": risk.action,
        "Owner ID": risk.owner_id,
        "Registered": risk.created_at,
        "Registered by ID": risk.created_by_id,
        "Original CAPA ID": risk.capa_id,
        "Review date": review.next_review_on if review else risk.first_review_on,
        "Review number": review.number if review else None,
        "What changed": review.changes if review else None,
        "Reviewed": review.reviewed_at if review else None,
        "Reviewed by ID": review.reviewed_by_id if review else None,
        "Review CAPA ID": review.capa_id if review else None,
        "Retirement reason": review.reason if review else None,
    }


def _events(risk):
    return AuditEvent.objects.filter(
        object_type=risk._meta.label_lower,
        object_id=str(risk.pk),
        action__startswith="service_risk.",
    )


ADAPTERS = {risks.FAMILY: history.Adapter("Service risk", _subject, _fields, _events)}
