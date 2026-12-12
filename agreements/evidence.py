"""Keep each distinct replacement and authorize earlier files like the current one."""

from django.core.exceptions import ValidationError
from django.http import Http404

from accounts.acting import acting_change
from attachments import scanning
from attachments.downloads import checked_file_response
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
    item = AgreementFile.objects.create(
        agreement=agreement,
        uploaded_by=actor,
        extension=upload.extension,
        content_type=upload.content_type,
        size=upload.size,
        sha256=upload.sha256,
        data=upload.data,
    )
    scanning.register(item)


@acting_change
def download(*, actor, agreement_id, file_id):
    lock_enabled(selectors.MODULE)
    actor = selectors.staff(actor)
    agreement = selectors.locked_agreement(actor, agreement_id)
    item = agreement.files.defer(None).filter(pk=file_id).first()
    if item is None:
        raise Http404("No such file.")
    response = checked_file_response(
        item,
        filename=f"agreement-{agreement.pk}-file-{item.pk}.{item.extension}",
    )
    record_event(actor=actor, action="agreements.file_downloaded", obj=item)
    return response
