"""The approved copy shared with all active client organizations.

A later edit to a document's title is not a publication. Only the signed title can be
shown, searched or sorted in the portal, including when a ticket form names a document.
"""

from dataclasses import dataclass
from datetime import date

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import BinaryField, Func, IntegerField

from accounts.roles import has_role
from attachments import scanning
from core import modules, signoffs
from core.concurrency import one_reading, reading_account

from . import selectors, services
from .models import Document, DocumentType, Version


@dataclass(frozen=True)
class Instruction:
    document_id: int
    number: str
    title: str
    label: str
    effective_from: date
    scan: scanning.ScanState


def portal_reader(user):
    """For an account read in the same snapshot as its organization. No site grant needed."""
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_machine
        and user.client_id is not None
        and user.client.is_active
    )


def _published(document_id=None):
    today = services.laboratory_today()
    documents = Document.objects.filter(doc_type=DocumentType.CLIENT_INSTRUCTION)
    if document_id is not None:
        documents = documents.filter(pk=document_id)
    # Pick the same current version as selectors.with_current. Check the stored file in
    # PostgreSQL so a list or a form never fetches the files themselves.
    current = (
        selectors.in_effect(today)
        .filter(document__in=selectors.not_retired(documents, today))
        .order_by("document_id", "-effective_from", "-pk")
        .distinct("document_id")
        .select_related("document", "approval")
        .annotate(
            file_size=Func("file__data", function="octet_length", output_field=IntegerField()),
            digest=Func("file__data", function="sha256", output_field=BinaryField()),
        )
    )
    for version in scanning.with_scan_state(current):
        if (
            version.file_size != version.size
            or version.digest.hex() != version.sha256
            or not services.decision_intact(version, version.approval)
        ):
            continue
        signed = signoffs.signed(version.approval)["record"]["document"]
        title = signed.get("title")
        if (
            signed.get("type") != DocumentType.CLIENT_INSTRUCTION
            or signed.get("number") != version.document.number
            or not isinstance(title, str)
            or not title.strip()
        ):
            continue
        yield (
            version,
            Instruction(
                version.document_id,
                version.document.number,
                title,
                version.label,
                version.effective_from,
                scanning.state(version),
            ),
        )


def _require_reader(request):
    modules.require_enabled(services.MODULE)
    if not portal_reader(reading_account(request)):
        raise PermissionDenied


def library(request):
    """Refresh the portal account inside the page's single reading."""
    _require_reader(request)
    return [row for _, row in _published()]


def current_file(request, document_id):
    """As for library(), resolving the document afresh even for an old download link."""
    _require_reader(request)
    if document_id is None:
        raise Version.DoesNotExist
    for version, _ in _published(document_id):
        return version, selectors.file_bytes(version)
    raise Version.DoesNotExist


def _form_instruction(user, document_id, *, preview):
    if document_id is None or not user.is_authenticated:
        return None
    with one_reading():
        if not modules.is_enabled(services.MODULE):
            return None
        account = get_user_model().objects.select_related("client").filter(pk=user.pk).first()
        if account is None or account.client_id != user.client_id:
            return None
        if not (has_role(account, "admin") if preview else portal_reader(account)):
            return None
        return next((row for _, row in _published(document_id)), None)


def current_instruction(user, document_id):
    """Optional download on a client ticket form. A dormant link reveals nothing."""
    return _form_instruction(user, document_id, preview=False)


def preview_instruction(user, document_id):
    """What the form administrator can preview, without granting a portal download."""
    return _form_instruction(user, document_id, preview=True)
