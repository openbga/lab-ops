"""Agreement revisions follow the reader's current organization and reviewer access."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history
from core.concurrency import _IN_OWN_READING
from core.models import AuditEvent

from . import selectors

FAMILY = "agreement"


def _subject(actor, pk):
    if _IN_OWN_READING.get():
        record = get_object_or_404(selectors.agreements(actor), pk=pk)
    else:
        record = selectors.locked_agreement(actor, pk)
    return history.Subject(
        record, f"{record.number} · {record.title}", reverse("agreements:detail", args=[pk])
    )


def _fields(record):
    item = record.files.latest("pk")
    fields = {
        "Agreement": record.number,
        "Client ID": record.client_id,
        "Supplier ID": record.supplier_id,
        "Title": record.title,
        "Starts on": record.starts_on,
        "Ends on": record.ends_on,
        "Reviewer ID": record.reviewer_id,
        "Review due on": record.review_due_on,
        "Created at": record.created_at,
        "Created by ID": record.created_by_id,
        "Ended at": record.ended_at,
        "Ended by ID": record.ended_by_id,
        "End reason": record.end_reason,
        "File ID": item.pk,
        "File extension": item.extension,
        "File size (bytes)": item.size,
        "File SHA-256": item.sha256,
        "Uploaded at": item.uploaded_at,
        "Uploaded by ID": item.uploaded_by_id,
    }
    for number, review in enumerate(record.reviews.order_by("pk"), 1):
        prefix = f"Review {number} · "
        fields.update(
            {
                prefix + "Reviewed on": review.reviewed_on,
                prefix + "Reviewed by ID": review.reviewed_by_id,
                prefix + "Recorded at": review.recorded_at,
                prefix + "Outcome": review.get_outcome_display(),
                prefix + "Note": review.note,
                prefix + "Next due on": review.next_due_on,
                prefix + "File ID": review.file_id,
            }
        )
    return fields


def _events(record):
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower,
        object_id=str(record.pk),
        action__startswith="agreements.agreement_",
    )


ADAPTERS = {FAMILY: history.Adapter("Agreement", _subject, _fields, _events)}
