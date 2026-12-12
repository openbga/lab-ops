"""Register and evaluate suppliers, retaining earlier decisions in the record history."""

from datetime import date

from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.acting import acting_change
from core import history
from core.audit import record_event
from core.modules import lock_enabled
from documents.services import laboratory_today

from . import selectors
from .models import Approval, Kind, Supplier
from .supplier_history import FAMILY


def text(field, value, limit=2000, *, required=True):
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValidationError({field: "This field is required."})
    value = value.strip()
    if len(value) > limit or "\x00" in value:
        raise ValidationError({field: f"Enter valid text of up to {limit} characters."})
    return value


def check_revision(record, expected_revision):
    if type(expected_revision) is not int or record.revision != expected_revision:
        raise ValidationError("This record changed after you opened it. Reload it before saving.")


def _details(name, kind, service, certificate_number, approval, evaluated_on, evaluation_note):
    if kind not in Kind.values:
        raise ValidationError({"kind": "Choose a supplier kind."})
    if approval not in Approval.values:
        raise ValidationError({"approval": "Choose an approval status."})
    if approval != Approval.PENDING and evaluated_on is None:
        raise ValidationError({"evaluated_on": "Enter the evaluation date."})
    if evaluated_on is not None and (
        type(evaluated_on) is not date or evaluated_on > laboratory_today()
    ):
        raise ValidationError({"evaluated_on": "Enter today or an earlier date."})
    return {
        "name": text("name", name, 160),
        "kind": kind,
        "service": text("service", service, 1000),
        "certificate_number": text("certificate_number", certificate_number, 100, required=False),
        "approval": approval,
        "evaluated_on": evaluated_on,
        "evaluation_note": text("evaluation_note", evaluation_note, required=False),
    }


def _actor(actor):
    lock_enabled(selectors.MODULE)
    return selectors.require_manager(actor)


def _log(actor, supplier, action):
    record_event(
        actor=actor,
        obj=supplier,
        action=f"agreements.supplier_{action}",
        before={"revision": supplier.revision - 1} if supplier.revision > 1 else {},
        after={"revision": supplier.revision},
    )
    return supplier


@acting_change
@history.change
def create(
    *,
    actor,
    name,
    kind,
    service,
    certificate_number="",
    approval=Approval.PENDING,
    evaluated_on=None,
    evaluation_note="",
):
    actor = _actor(actor)
    details = _details(
        name, kind, service, certificate_number, approval, evaluated_on, evaluation_note
    )
    supplier = Supplier.objects.create(created_by=actor, **details)
    history.track(FAMILY, supplier, created=True)
    return _log(actor, supplier, "created")


def _active(actor, supplier, expected_revision):
    current = selectors.hold_supplier(actor, supplier.pk)
    check_revision(current, expected_revision)
    if current.retired_at:
        raise ValidationError("This supplier is already retired.")
    history.track(FAMILY, current)
    return current


@acting_change
@history.change
def edit(*, actor, supplier, expected_revision, reason, **details):
    actor = _actor(actor)
    current = _active(actor, supplier, expected_revision)
    text("reason", reason)
    changes = _details(**details)
    if all(getattr(current, key) == value for key, value in changes.items()):
        raise ValidationError("Change at least one supplier detail before saving.")
    for key, value in changes.items():
        setattr(current, key, value)
    current.revision += 1
    current.save(update_fields=[*changes, "revision"])
    return _log(actor, current, "edited")


@acting_change
@history.change
def retire(*, actor, supplier, expected_revision, reason):
    actor = _actor(actor)
    current = _active(actor, supplier, expected_revision)
    current.retirement_reason = text("reason", reason)
    current.retired_at = timezone.now()
    current.retired_by = actor
    current.revision += 1
    current.save(update_fields=["retired_at", "retired_by", "retirement_reason", "revision"])
    return _log(actor, current, "retired")
