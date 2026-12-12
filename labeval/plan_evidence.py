"""Files shared by validation requirements and test runs. Check access via their parent."""

import hashlib

from django.core.exceptions import ValidationError
from django.db import connection
from django.http import Http404

from attachments.downloads import file_response
from attachments.services import check_batch

from .models import ValidationEvidence, ValidationEvidenceBlob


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


def evidence_bytes(evidence):
    try:
        data = bytes(evidence.blob.data)
    except ValidationEvidenceBlob.DoesNotExist:
        raise ValidationError("This evidence file is missing.") from None
    if len(data) != evidence.size or hashlib.sha256(data).hexdigest() != evidence.sha256:
        raise ValidationError("This evidence file no longer matches its checksum.")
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
