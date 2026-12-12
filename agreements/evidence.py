"""Keep each distinct replacement and authorize earlier files like the current one."""

import hashlib

from django.core.exceptions import ValidationError
from django.http import Http404

from accounts.acting import acting_change
from attachments.downloads import file_response
from attachments.services import check_batch
from core.audit import record_event
from core.modules import lock_enabled

from . import selectors
from .models import AgreementFile


def _inspect(files, *, agreement=None):
    """Reinspect even a duplicate under today's upload limits."""
    files = list(files)
    if not files and agreement is not None:
        return None
    if len(files) != 1:
        raise ValidationError({"files": "Choose one agreement file."})
    try:
        upload = check_batch(files)[0]
    except ValidationError as exc:
        raise ValidationError({"files": exc.messages}) from exc
    if agreement is not None and agreement.files.latest("pk").sha256 == upload.sha256:
        return None
    return upload


def _attach(actor, agreement, upload):
    AgreementFile.objects.create(
        agreement=agreement,
        uploaded_by=actor,
        extension=upload.extension,
        content_type=upload.content_type,
        size=upload.size,
        sha256=upload.sha256,
        data=upload.data,
    )


@acting_change
def download(*, actor, agreement_id, file_id):
    lock_enabled(selectors.MODULE)
    actor = selectors.staff(actor)
    agreement = selectors.locked_agreement(actor, agreement_id)
    item = agreement.files.defer(None).filter(pk=file_id).first()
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
        filename=f"agreement-{agreement.pk}-file-{item.pk}.{item.extension}",
    )
    record_event(actor=actor, action="agreements.file_downloaded", obj=item)
    return response
