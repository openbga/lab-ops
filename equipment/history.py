"""An asset and all its events share one revision and access policy."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history
from core.models import AuditEvent

from . import selectors


def _subject(actor, pk):
    asset = get_object_or_404(history.locked(selectors.assets(actor)), pk=pk)
    return history.Subject(asset, asset.number, reverse("equipment:detail", args=[pk]))


def _fields(asset):
    values = {
        "Equipment": asset.number,
        "Tag": asset.tag,
        "Name": asset.name,
        "Custodian ID": asset.custodian_id,
        "Performing laboratory ID": asset.laboratory_id,
        "Location": asset.location,
        "Manufacturer": asset.manufacturer,
        "Model": asset.model,
        "Serial number": asset.serial_number,
        "Calibration due": asset.calibration_due_on,
        "Maintenance due": asset.maintenance_due_on,
        "Created by ID": asset.created_by_id,
        "Created at": asset.created_at,
        "Retired by ID": asset.retired_by_id,
        "Retired at": asset.retired_at,
        "Retirement reason": asset.retirement_reason,
    }
    for event in asset.events.all():
        prefix = f"{event.get_kind_display()} {event.pk} · "
        values.update(
            {
                prefix + "Event date": event.occurred_on,
                prefix + "Note": event.note,
                prefix + "Next due date": event.next_due_on,
                prefix + "Recorded by ID": event.recorded_by_id,
                prefix + "Recorded at": event.recorded_at,
            }
        )
    return values


def _events(asset):
    return AuditEvent.objects.filter(
        object_type=asset._meta.label_lower,
        object_id=str(asset.pk),
        action__startswith="equipment.",
    )


ADAPTERS = {"equipment": history.Adapter("Equipment", _subject, _fields, _events)}
