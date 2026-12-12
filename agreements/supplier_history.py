"""Supplier evaluations and corrections use the register's current access rules."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history
from core.concurrency import _IN_OWN_READING
from core.models import AuditEvent

from . import selectors

FAMILY = "supplier"


def _subject(actor, pk):
    if _IN_OWN_READING.get():
        record = get_object_or_404(selectors.suppliers(actor), pk=pk)
    else:
        record = selectors.hold_supplier(actor, pk)
    return history.Subject(
        record, f"{record.number} · {record.name}", reverse("agreements:supplier", args=[pk])
    )


def _fields(record):
    return {
        "Supplier": record.number,
        "Name": record.name,
        "Kind": record.get_kind_display(),
        "Service": record.service,
        "Certificate number": record.certificate_number,
        "Approval": record.get_approval_display(),
        "Evaluated on": record.evaluated_on,
        "Evaluation notes": record.evaluation_note,
        "Created by ID": record.created_by_id,
        "Created at": record.created_at,
        "Retired by ID": record.retired_by_id,
        "Retired at": record.retired_at,
        "Retirement reason": record.retirement_reason,
    }


def _events(record):
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower,
        object_id=str(record.pk),
        action__startswith="agreements.supplier_",
    )


ADAPTERS = {FAMILY: history.Adapter("Supplier", _subject, _fields, _events)}
