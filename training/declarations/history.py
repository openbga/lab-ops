"""Declaration disclosures and review notes stay in scoped personnel history."""

from django.urls import reverse

from core import history, signoffs
from core.models import AuditEvent
from training.personnel.history import authorized

from . import signing
from .models import DeclarationAssignment


def _authorize(actor, pk):
    record = authorized(actor, DeclarationAssignment, pk)
    return history.Subject(
        record,
        f"{record.number} · {record.title}",
        reverse("training:declarations:detail", args=[pk]),
    )


def _responses(record):
    # Read all responses and reviews once for both verification and comparison.
    if not hasattr(record, "_history_responses"):
        record._history_responses = {
            row.sign_off_id: row for row in record.responses.select_related("review")
        }
    return record._history_responses


def _fields(record):
    fields = {
        "Declaration": record.number,
        "Person ID": record.person_id,
        "Title": record.title,
        "Statement": record.statement,
        "Repeat interval (months)": record.repeat_months,
        "First due date": record.first_due_on,
        "Next due date": record.next_due_on,
        "Assigned by ID": record.created_by_id,
        "Assigned at": record.created_at,
        "Stopped by ID": record.stopped_by_id,
        "Stopped at": record.stopped_at,
        "Stop reason": record.stop_reason,
    }
    for response in _responses(record).values():
        prefix = f"Response {response.pk} · "
        fields.update(
            {
                prefix + "Signature ID": response.sign_off_id,
                prefix + "Signed on": response.signed_on,
                prefix + "Due date": response.due_on,
                prefix + "Next due date": response.next_due_on,
                prefix + "Interest disclosed": response.has_interest,
                prefix + "Disclosure": response.disclosure,
                prefix + "Reason": response.reason,
            }
        )
        if review := getattr(response, "review", None):
            fields.update(
                {
                    prefix + "Reviewed by ID": review.reviewed_by_id,
                    prefix + "Reviewed at": review.reviewed_at,
                    prefix + "Review note": review.note,
                }
            )
    return fields


def _events(record):
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower,
        object_id=str(record.pk),
        action__startswith="training.declaration_",
    )


def _signatures(record):
    return signoffs.for_record(signing.RECORD_TYPE, record.pk)


def _signature_intact(record, row):
    response = _responses(record).get(row.pk)
    if response is None:
        return False
    response.sign_off = row
    return signing.intact(response)


ADAPTERS = {
    signing.KIND: history.Adapter(
        "Staff declaration",
        _authorize,
        _fields,
        _events,
        signatures=_signatures,
        signature_intact=_signature_intact,
    )
}
