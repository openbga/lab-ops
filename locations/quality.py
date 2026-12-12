"""Location labels for a shared quality system. A label never grants access to a ticket."""

from django import forms
from django.core.exceptions import ValidationError
from django.db import OperationalError, connection, transaction
from django.db.models import Q

from jobs.locks import is_lock_unavailable, share_lock

from .models import PerformingLaboratory

WHOLE = "Whole organization"
UNCHANGED = object()
ORGANIZATION = "organization"


def label(laboratory):
    return laboratory.name if laboratory is not None else WHOLE


def active_laboratory(record):
    """A suggested initial value only. The receiving service rechecks it under lock."""
    laboratory = record.laboratory
    return laboratory if laboratory and laboratory.is_active else None


def _choice_name(laboratory):
    name = label(laboratory)
    return name if laboratory.is_active else f"{name} (inactive)"


class LaboratoryChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return _choice_name(obj)


def laboratory_field():
    return LaboratoryChoice(
        label="Performing laboratory",
        queryset=PerformingLaboratory.objects.filter(is_active=True),
        empty_label=WHOLE,
        required=False,
    )


def include_current(field, existing_laboratory_id):
    if existing_laboratory_id is not None:
        field.queryset = PerformingLaboratory.objects.filter(
            Q(is_active=True) | Q(pk=existing_laboratory_id)
        )


def resolve_laboratory(laboratory, *, current_id=None):
    """Recheck an assignment under the parent record lock, preserving retired selections."""
    if laboratory is UNCHANGED:
        pk = current_id
    elif laboratory is None:
        return None
    elif isinstance(laboratory, PerformingLaboratory) and laboratory.pk is not None:
        pk = laboratory.pk
    else:
        raise ValidationError({"laboratory": "Choose a performing laboratory."})
    if pk is None:
        return None
    if not connection.in_atomic_block:
        raise RuntimeError("Record the laboratory inside the quality record's transaction.")
    try:
        with transaction.atomic():
            share_lock(PerformingLaboratory, [pk], nowait=True)
    except OperationalError as exc:
        if not is_lock_unavailable(exc):
            raise
        raise ValidationError(
            {"laboratory": "Someone is editing this laboratory. Try again."}
        ) from exc
    found = PerformingLaboratory.objects.filter(pk=pk).first()
    if not found or (not found.is_active and pk != current_id):
        raise ValidationError({"laboratory": "Choose an active performing laboratory."})
    return found


def _choices():
    yield "", "All laboratories"
    yield ORGANIZATION, WHOLE
    for laboratory in PerformingLaboratory.objects.only("name", "is_active"):
        yield str(laboratory.pk), _choice_name(laboratory)


def laboratory_filter():
    return forms.ChoiceField(label="Performing laboratory", choices=_choices, required=False)


def filter_laboratory(rows, selection, *, field="laboratory"):
    """Apply the validated selection without widening the calling list’s scope."""
    if not selection:
        return rows
    if selection == ORGANIZATION:
        return rows.filter(**{f"{field}__isnull": True})
    return rows.filter(**{f"{field}_id": selection})
