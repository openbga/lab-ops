"""Optional, immutable credential evidence, including files replaced or removed."""

import hashlib

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404

from attachments.downloads import file_response
from attachments.services import check_batch
from core.audit import record_event

from .models import CredentialFile


def _replace(*, actor, credential, files, remove_file=False):
    """Return the new pointer for the service holding the authorized credential."""
    files = list(files)
    if len(files) > 1:
        raise ValidationError({"files": "Choose only one file."})
    if remove_file:
        if files:
            raise ValidationError({"files": "Choose a replacement or remove the file."})
        return None

    current = credential.files.get(pk=credential.evidence_id) if credential.evidence_id else None
    if not files:
        return current
    try:
        # Inspect even an apparent duplicate again under the current limits.
        upload = check_batch(files)[0]
    except ValidationError as exc:
        raise ValidationError({"files": exc.messages}) from exc
    if current and current.sha256 == upload.sha256:
        return current
    return CredentialFile.objects.create(
        credential=credential,
        uploaded_by=actor,
        extension=upload.extension,
        content_type=upload.content_type,
        size=upload.size,
        sha256=upload.sha256,
        data=upload.data,
    )


@transaction.atomic
def download(*, actor, person_id, credential_id, file_id):
    """Read current and earlier files under the same live personnel assignment."""
    from .services import hold_reader

    actor = hold_reader(actor=actor, person_id=person_id)
    item = (
        CredentialFile.objects.defer(None)
        .filter(pk=file_id, credential_id=credential_id, credential__person_id=person_id)
        .first()
    )
    if (
        item is None
        or len(item.data) != item.size
        or hashlib.sha256(item.data).hexdigest() != item.sha256
    ):
        raise Http404("No such file.")
    response = file_response(
        item.data,
        content_type=item.content_type,
        size=item.size,
        filename=f"credential-{item.credential_id}-file-{item.pk}.{item.extension}",
    )
    record_event(actor=actor, action="training.credential_file_downloaded", obj=item)
    return response
