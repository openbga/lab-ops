"""Retention follows each owner's metadata permissions, independently of download availability."""

from django.db.models import F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.http import Http404
from django.urls import reverse

from accounts.roles import require_staff
from agreements import selectors as agreements
from agreements.models import AgreementFile
from attachments.models import Attachment
from core.models import LabCertificateFile, LabLogo
from desk.models import ServiceRequest
from desk.permissions import is_supervisor
from desk.selectors import staff_requests
from desk.services import locked_staff_request
from documents import selectors as documents
from documents.models import Version
from documents.services import may_manage
from internal_audits.models import AuditFile
from internal_audits.selectors import staff_audits
from labeval.common import require_reader
from labeval.models import Requirement, TestRun, ValidationEvidence
from locations.models import PerformingLaboratory
from nonconformance.capa_selectors import staff_capas
from nonconformance.models import CapaEvidenceFile, RecordFile
from nonconformance.selectors import staff_nonconformances
from retention.catalog import Source, day
from retention.services import held_condition
from ticket_mail import policy, review
from ticket_mail.models import HeldFile, HeldMessage
from training.personnel.models import CredentialFile
from training.personnel.selectors import personnel_scope


def _tickets(actor):
    # The request_closed_at constraint limits this date to closed tickets.
    return staff_requests(actor).only("pk", "number").annotate(retained_on=day("closed_at"))


def _lock_ticket(actor, pk):
    try:
        locked_staff_request(actor, pk, hold_category=True)
    except ServiceRequest.DoesNotExist as exc:
        raise Http404 from exc


def _lock_attachment(actor, row):
    # Match attachments.services.withdraw_attachment's order before rechecking ticket access.
    Attachment.objects.select_for_update().only("pk").get(pk=row.pk)
    _lock_ticket(actor, row.request_id)


def _including_withdrawn(actor, files):
    return files if is_supervisor(actor) else files.filter(withdrawn_at__isnull=True)


def _ticket_files(actor):
    files = Attachment.objects.filter(request__in=staff_requests(actor))
    return (
        _including_withdrawn(actor, files)
        .only("pk", "request_id")
        .annotate(retained_on=day("uploaded_at"))
    )


def _nonconformance_files(actor):
    files = RecordFile.objects.filter(nonconformance__in=staff_nonconformances(actor))
    return (
        _including_withdrawn(actor, files)
        .only("pk", "nonconformance_id")
        .annotate(retained_on=day("added_at"))
    )


def _capa_files(actor):
    files = CapaEvidenceFile.objects.filter(action__capa__in=staff_capas(actor))
    return (
        _including_withdrawn(actor, files)
        .only("pk")
        .annotate(retained_on=day("added_at"), capa_id=F("action__capa_id"))
    )


def _audit_files(actor):
    files = AuditFile.objects.filter(audit__in=staff_audits(actor))
    return (
        _including_withdrawn(actor, files)
        .only("pk", "audit_id")
        .annotate(retained_on=day("added_at"))
    )


def _document_versions(actor):
    # This register covers drafts and retired versions, so require document management.
    if not may_manage(actor):
        return Version.objects.none()
    return (
        Version.objects.filter(document__in=documents.staff_documents(actor))
        .only("pk", "document_id")
        .annotate(retained_on=day("created_at"))
    )


def _validation_files(actor):
    require_reader(actor)
    # Evidence can be reused on successive plans. A replacement can also leave the
    # earlier upload in history alone. Count each upload once, linking it where possible.
    requirements = Requirement.objects.filter(evidence=OuterRef("pk")).order_by("-pk")
    runs = TestRun.objects.filter(evidence=OuterRef("pk")).order_by("-pk")
    return ValidationEvidence.objects.only("pk").annotate(
        retained_on=day("uploaded_at"),
        system_id=Coalesce(
            Subquery(requirements.values("plan__version__system_id")[:1]),
            Subquery(runs.values("test__plan__version__system_id")[:1]),
        ),
    )


def _agreement_files(actor):
    return (
        AgreementFile.objects.filter(agreement__in=agreements.agreements(actor))
        .only("pk", "agreement_id")
        .annotate(retained_on=day("uploaded_at"))
    )


def _credential_files(actor):
    # Former staff and earlier uploads remain part of the personnel record.
    return (
        CredentialFile.objects.filter(personnel_scope(actor, "credential__person_id"))
        .only("pk", "credential_id")
        .annotate(retained_on=day("uploaded_at"), person_id=F("credential__person_id"))
    )


def _certificate_files(actor):
    require_staff(actor)
    return LabCertificateFile.objects.only("pk", "laboratory_id").annotate(
        retained_on=day("uploaded_at")
    )


def _logos(actor):
    require_staff(actor)
    profiles = PerformingLaboratory.objects.filter(logo=OuterRef("pk")).order_by("pk")
    return LabLogo.objects.only("pk").annotate(
        retained_on=day("uploaded_at"), laboratory_id=Subquery(profiles.values("pk")[:1])
    )


def _profile(row):
    return reverse("lab-profile", args=[row.laboratory_id]) if row.laboratory_id else None


MAIL_FILES = "mail-files"


def _can_review_mail(actor):
    return policy.active() is not None and policy.can_review(actor)


def _mail_files(actor):
    # pending() authorizes the reviewer and holds the mailbox through a write.
    # After a decision the file ID and date survive here only to release an existing hold.
    pending = review.pending(actor).filter(pk=OuterRef("message_id")).order_by()
    return (
        HeldFile.objects.only("pk")
        .annotate(
            pending_id=Subquery(pending.values("pk")),
            retained_on=day("message__receipt__received_at"),
        )
        .filter(
            Q(pending_id__isnull=False)
            | (Q(message__review__isnull=False) & held_condition(MAIL_FILES))
        )
    )


def _lock_message(actor, row):
    # Serialize with a mailbox decision before the catalog rechecks the file and its hold.
    HeldMessage.objects.select_for_update(of=("self",)).only("pk").get(files__pk=row.pk)


SOURCES = (
    Source(
        "tickets",
        "tickets",
        "Tickets",
        "Closed on",
        _tickets,
        str,
        lambda row: reverse("desk:request-detail", args=[row.pk]),
        number_field="number",
        lock=lambda actor, row: _lock_ticket(actor, row.pk),
    ),
    Source(
        "ticket-files",
        "files",
        "Ticket attachments",
        "Uploaded on",
        _ticket_files,
        lambda row: f"Ticket file {row.pk}",
        lambda row: reverse("desk:request-detail", args=[row.request_id]),
        lock=_lock_attachment,
    ),
    Source(
        "nonconformance-files",
        "files",
        "Nonconformance files",
        "Uploaded on",
        _nonconformance_files,
        lambda row: f"Nonconformance file {row.pk}",
        lambda row: reverse("nonconformance:detail", args=[row.nonconformance_id]),
        module="nonconformance",
    ),
    Source(
        "capa-files",
        "files",
        "CAPA evidence files",
        "Uploaded on",
        _capa_files,
        lambda row: f"CAPA file {row.pk}",
        lambda row: reverse("nonconformance:capa-detail", args=[row.capa_id]),
        module="nonconformance",
    ),
    Source(
        "audit-files",
        "files",
        "Internal audit files",
        "Uploaded on",
        _audit_files,
        lambda row: f"Audit file {row.pk}",
        lambda row: reverse("internal_audits:detail", args=[row.audit_id]),
        module="internal_audits",
    ),
    Source(
        "document-files",
        "files",
        "Controlled document versions",
        "Uploaded on",
        _document_versions,
        lambda row: f"Document version {row.pk}",
        lambda row: reverse("documents:detail", args=[row.document_id]),
        module="documents",
    ),
    Source(
        "validation-files",
        "files",
        "Lab eVal evidence files",
        "Uploaded on",
        _validation_files,
        lambda row: f"Lab eVal file {row.pk}",
        lambda row: (
            reverse("labeval:system-detail", args=[row.system_id]) if row.system_id else None
        ),
        module="labeval",
    ),
    Source(
        "agreement-files",
        "files",
        "Agreement files",
        "Uploaded on",
        _agreement_files,
        lambda row: f"Agreement file {row.pk}",
        lambda row: reverse("agreements:detail", args=[row.agreement_id]),
        module="agreements",
        lock=lambda actor, row: agreements.locked_agreement(actor, row.agreement_id),
    ),
    Source(
        "credential-files",
        "files",
        "Credential files",
        "Uploaded on",
        _credential_files,
        lambda row: f"Credential file {row.pk}",
        lambda row: reverse("training:personnel:detail", args=[row.person_id, row.credential_id]),
        module="training",
    ),
    Source(
        "certificate-files",
        "files",
        "Laboratory certificate files",
        "Uploaded on",
        _certificate_files,
        lambda row: f"Certificate file {row.pk}",
        _profile,
    ),
    Source(
        "logos",
        "files",
        "Laboratory logos",
        "Uploaded on",
        _logos,
        lambda row: f"Logo {row.pk}",
        _profile,
    ),
    Source(
        MAIL_FILES,
        "files",
        "Held email attachments",
        "Received on",
        _mail_files,
        lambda row: f"Held email file {row.pk}",
        lambda row: (
            reverse("ticket_mail:review", args=[row.pending_id]) if row.pending_id else None
        ),
        allowed=_can_review_mail,
        lock=_lock_message,
    ),
)
