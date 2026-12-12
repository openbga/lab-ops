"""Attachment metadata and originals for a single locked ticket record."""

from dataclasses import dataclass
from hashlib import sha256
from zipfile import ZIP_DEFLATED, ZipFile

from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.exceptions import PermissionDenied

from attachments import scanning
from attachments.inspection import KINDS
from attachments.models import Attachment
from attachments.services import file_bytes, readable_attachment
from desk.models import ServiceRequest
from desk.permissions import is_supervisor
from desk.selectors import staff_requests

from .errors import ExportUnavailable

STYLESHEET = "css/ticket-record.css"
UNVERIFIED = "An attachment could not be verified for this export."


def _path(attachment):
    return f"files/attachment-{attachment.pk}.{attachment.extension}"


@dataclass(frozen=True)
class FileRow:
    attachment: Attachment
    scan: scanning.ScanState
    supervisor: bool

    @property
    def permitted(self):
        return self.scan.available and (not self.attachment.is_withdrawn or self.supervisor)

    @property
    def path(self):
        if self.permitted and self.attachment.extension in KINDS:
            return _path(self.attachment)
        return ""


def file_list(actor, ticket):
    """List the ordinary staff-visible metadata with the ticket already held."""
    scope = staff_requests(actor).filter(pk=ticket.pk).values("pk")
    attachments = (
        Attachment.objects.filter(request_id__in=scope, entry__request_id=ticket.pk)
        .select_related("entry")
        .only(
            "request_id",
            "entry__kind",
            "entry__created_at",
            "original_name",
            "extension",
            "content_type",
            "size",
            "withdrawn_at",
        )
    )
    supervisor = is_supervisor(actor)
    return [
        FileRow(file, scanning.state(file), supervisor)
        for file in scanning.with_scan_state(attachments)
    ]


def _write_attachment(archive, actor, ticket, row):
    if row.attachment.request_id != ticket.pk:
        raise ExportUnavailable(UNVERIFIED)
    try:
        attachment = readable_attachment(actor, row.attachment.pk)
    except (Attachment.DoesNotExist, PermissionDenied) as exc:
        raise ExportUnavailable(UNVERIFIED) from exc

    kind = KINDS.get(attachment.extension)
    if (
        attachment.request_id != ticket.pk
        or attachment.entry.request_id != ticket.pk
        or kind is None
        or attachment.content_type != kind.content_type
        or row.path != _path(attachment)
    ):
        raise ExportUnavailable(UNVERIFIED)

    try:
        data = bytes(file_bytes(attachment))
    except (Attachment.DoesNotExist, scanning.FileHeld) as exc:
        raise ExportUnavailable(UNVERIFIED) from exc
    archive.writestr(row.path, data)
    return attachment


def write_archive(output, actor, ticket, report, files):
    """Write the portable report and each permitted file. Return the attachments read."""
    if not staff_requests(actor).filter(pk=ticket.pk).exists():
        raise ServiceRequest.DoesNotExist
    try:
        with staticfiles_storage.open(STYLESHEET, "rb") as source:
            stylesheet = source.read()
    except OSError as exc:
        raise ExportUnavailable("The record stylesheet is unavailable.") from exc

    manifest = []
    included = []
    with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
        for path, data in (("record.html", report), ("record.css", stylesheet)):
            archive.writestr(path, data)
            manifest.append(f"{sha256(data).hexdigest()}  {path}\n")
        for row in files:
            if row.permitted:
                attachment = _write_attachment(archive, actor, ticket, row)
                manifest.append(f"{attachment.sha256}  {row.path}\n")
                included.append(attachment)
        archive.writestr("SHA256SUMS", "".join(manifest))
    return included
