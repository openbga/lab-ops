"""Files shared by validation requirements and test runs. Check access via their parent."""

from django.core.exceptions import ValidationError
from django.db import connection
from django.http import Http404

from attachments import scanning
from attachments.downloads import file_response
from attachments.services import check_batch

from .models import ValidationEvidence, ValidationEvidenceBlob

MISSING = "This evidence file is missing."
MISMATCH = "This evidence file no longer matches its checksum."


def save_files(actor, files):
    """Reinspect in the transaction of the change and its audit event."""
    if not connection.in_atomic_block:
        raise RuntimeError("Save evidence with the requirement or test run.")
    saved = []
    for item in check_batch(files):
        evidence = ValidationEvidence.objects.create(
            original_name=item.name,
            extension=item.extension,
            size=item.size,
            sha256=item.sha256,
            content_type=item.content_type,
            uploaded_by=actor,
        )
        ValidationEvidenceBlob.objects.create(evidence=evidence, data=item.data)
        scanning.register(evidence)
        saved.append(evidence)
    return saved


def evidence_facts(evidence):
    """What a sign-off and the history keep. The original filename stays out of both."""
    return {
        "id": evidence.pk,
        "size": evidence.size,
        "content_type": evidence.content_type,
        "sha256": evidence.sha256,
    }


def requirement_hold(items):
    """Refresh the evidence states together for a plan page or a locked approval."""
    files = scanning.preload(item.evidence for item in items if item.evidence_id)
    for file in files:
        scan = scanning.state(file)
        if not scan.available:
            return f"{file} is unavailable. {scan.reason or scan.label}"
    return ""


def evidence_bytes(evidence):
    try:
        data = bytes(evidence.blob.data)
    except ValidationEvidenceBlob.DoesNotExist:
        raise ValidationError(MISSING) from None
    try:
        scanning.require_available(evidence, data)
    except scanning.IntegrityMismatch:
        raise ValidationError(MISMATCH) from None
    return data


def download(evidence):
    try:
        data = evidence_bytes(evidence)
    except ValidationError as exc:
        raise Http404 from exc
    return file_response(
        data,
        content_type=evidence.content_type,
        size=evidence.size,
        filename=evidence.download_name,
    )
