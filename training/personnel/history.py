"""Current personnel scope also governs comparisons, earlier files and exports."""

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history, modules
from core.concurrency import _IN_OWN_READING
from core.models import AuditEvent, RecordRevision
from core.signoffs import name_of

from . import selectors, services
from .models import Credential, PersonnelFile

POSITION = "position_version_id"


def _authorized(actor, model, pk):
    # Identify the immutable subject first. Exports then hold the same assignment
    # and account locks as a download. A page has a single database snapshot.
    modules.require_enabled("training")
    person_id = model.objects.filter(pk=pk).values_list("person_id", flat=True).first()
    if person_id is None:
        raise Http404
    try:
        if _IN_OWN_READING.get():
            selectors.require_person(actor, person_id)
        else:
            services.hold_reader(actor=actor, person_id=person_id)
    except PermissionDenied:
        # Do not distinguish a restricted record number from an unused one.
        raise Http404 from None
    return get_object_or_404(
        history.locked(model.objects.select_related("person")), pk=pk, person_id=person_id
    )


def _personnel(actor, pk):
    record = _authorized(actor, PersonnelFile, pk)
    record._positions = {}
    record._position_events = set()
    if modules.is_enabled("documents"):
        try:
            if not _IN_OWN_READING.get():
                modules.lock_enabled("documents")
        except modules.ModuleOff:
            pass
        else:
            _read_positions(actor, record)
    if not record._position_events and not _has_supervisor_history(record):
        raise Http404
    return history.Subject(
        record, name_of(record.person), reverse("training:person", args=[record.person_id])
    )


def _has_supervisor_history(record):
    return (
        record.supervisor_id is not None or _events(record, "training.supervisor_changed").exists()
    )


def show_history(actor, record, *, documents):
    """A private position can be the only reason an assignment record exists."""
    if not record:
        return False
    if _has_supervisor_history(record):
        return True
    if not documents:
        return False
    record._position_events = set()
    _read_positions(actor, record)
    return bool(record._position_events)


def _read_positions(actor, record):
    # The general change log never receives a document identifier. Use the
    # private revision to check both sides before releasing a correction reason.
    changes = RecordRevision.objects.filter(
        family="personnel_file", record_id=record.pk, delta__has_key=POSITION
    ).values_list("event_ids", f"delta__{POSITION}")
    ids = {value for _, pair in changes for value in pair if value}
    versions = selectors.readable_positions(actor).filter(pk__in=ids)
    record._positions = {
        str(row.pk): f"{row.document.number} · version {row.label}" for row in versions
    }
    for events, pair in changes:
        if all(not value or value in record._positions for value in pair):
            record._position_events.update(events)


def _personnel_fields(record):
    return {
        "Person ID": record.person_id,
        "Supervisor ID": record.supervisor_id,
        POSITION: record.position_version_id,
    }


def _project(actor, record, fields):
    label = record._positions.get(fields.pop(POSITION, None))
    if label:
        fields["Position description"] = label
    return fields


def _visible(actor, record, event):
    return event.action == "training.supervisor_changed" or event.pk in record._position_events


def _credential(actor, pk):
    record = _authorized(actor, Credential, pk)
    return history.Subject(
        record,
        f"{record.number} · {name_of(record.person)}",
        reverse("training:personnel:detail", args=[record.person_id, pk]),
    )


def _credential_fields(record):
    fields = {
        "Person ID": record.person_id,
        "Type": record.get_kind_display(),
        "Name": record.name,
        "Issuer": record.issuer,
        "Credential number": record.identifier,
        "Issued on": record.issued_on,
        "Valid until": record.valid_until,
        "Created at": record.created_at,
        "Created by ID": record.created_by_id,
        "Withdrawn at": record.withdrawn_at,
        "Withdrawn by ID": record.withdrawn_by_id,
        "Withdrawal reason": record.withdrawal_reason,
    }
    if record.evidence_id:
        item = record.files.get(pk=record.evidence_id)
        fields.update(
            {
                "File ID": item.pk,
                "File extension": item.extension,
                "File size (bytes)": item.size,
                "File SHA-256": item.sha256,
                "Uploaded at": item.uploaded_at,
                "Uploaded by ID": item.uploaded_by_id,
            }
        )
    return fields


def _events(record, *actions):
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower, object_id=str(record.pk), action__in=actions
    )


ADAPTERS = {
    "personnel_file": history.Adapter(
        "Personnel record",
        _personnel,
        _personnel_fields,
        lambda record: _events(record, "training.supervisor_changed", "training.position_changed"),
        project=_project,
        visible_event=_visible,
    ),
    "personnel_credential": history.Adapter(
        "Credential",
        _credential,
        _credential_fields,
        lambda record: _events(
            record,
            "training.credential_added",
            "training.credential_updated",
            "training.credential_withdrawn",
        ),
    ),
}
