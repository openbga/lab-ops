"""The retained file types, independently of which optional pages are enabled.

The identity always names the row that owns the metadata. Only the scan worker needs to
locate bytes across different types. Readers use their existing, authorized owner paths.
"""

from hashlib import sha256

from django.apps import apps
from django.db.models import Exists, OuterRef

# Metadata model -> path to its immutable bytes. A related blob shares the owner's PK.
BYTE_PATHS = {
    "attachments.attachment": "blob__data",
    "nonconformance.recordfile": "blob__data",
    "nonconformance.capaevidencefile": "blob__data",
    "internal_audits.auditfile": "blob__data",
    "documents.version": "file__data",
    "labeval.validationevidence": "blob__data",
    "agreements.agreementfile": "data",
    "training.credentialfile": "data",
    "core.labcertificatefile": "data",
    "core.lablogo": "image",
    "ticket_mail.heldfile": "content",
}


def identity(file):
    source = file._meta.label_lower
    if source not in BYTE_PATHS or file.pk is None:
        raise ValueError("Expected a stored file.")
    return source, file.pk


def metadata(file):
    """Held mail keeps the original content without separate digest or size columns."""
    source, _ = identity(file)
    if source == "ticket_mail.heldfile":
        return len(file.content), sha256(file.content).hexdigest()
    return file.size, file.sha256


def bytes_for(source, pk):
    path = BYTE_PATHS[source]
    model = apps.get_model(source)
    result = model._base_manager.filter(pk=pk).values_list(path, flat=True).first()
    return bytes(result) if result is not None else None


def unregistered(source, limit):
    """Find old uploads when the scanner is enabled, oldest within this source first."""
    from .models import ScanRequest

    model = apps.get_model(source)
    files = model._base_manager.filter(
        ~Exists(ScanRequest.objects.filter(source=source, object_id=OuterRef("pk")))
    ).order_by("pk")
    if source == "ticket_mail.heldfile":
        # Digest one file at a time, never pull an entire batch of attachments into memory.
        files = files.only("content")
    else:
        files = files.only("size", "sha256")
    return files[:limit].iterator(chunk_size=1 if source == "ticket_mail.heldfile" else limit)
