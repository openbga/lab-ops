"""Controlled-document history and independently locked reading requests."""

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.http import Http404
from django.urls import reverse

from accounts.roles import ROLES, require_role
from core import history, signoffs
from core.models import AuditEvent, SignOff
from core.modules import require_enabled
from locations import quality

from . import reading, selectors, services
from .models import (
    Document,
    DocumentType,
    ReadingAssignment,
    ReadingRequest,
    Review,
    ReviewOutcome,
    Version,
    VersionState,
)

_DOCUMENT_EVENTS = (
    "document.created",
    "document.edited",
    "document.retired",
    "document.version_added",
    "document.version_submitted",
    "document.version_approved",
    "document.version_returned",
    "document.version_withdrawn",
    "document.version_scheduled",
    "document.review_period_set",
    "document.reviewed",
    "document.reading_assigned",
    "document.reading_unassigned",
)
_ASKED = "document.reading_asked"
_ACKNOWLEDGED = "document.reading_acknowledged"


def _staff(actor):
    require_enabled(services.MODULE)
    actor = get_user_model().objects.filter(pk=actor.pk).first()
    if actor is None:
        raise Http404
    require_role(actor, *ROLES)
    return actor


def _authorize_document(actor, pk):
    actor = _staff(actor)
    document = history.locked(Document.objects.filter(pk=pk)).first()
    if document is None or not selectors.reads_every_version(actor, document):
        raise Http404
    return history.Subject(
        document, f"{document.number} · {document.title}", reverse("documents:detail", args=[pk])
    )


def _authorize_request(actor, pk):
    actor = _staff(actor)
    request = history.locked(
        ReadingRequest.objects.filter(pk=pk).select_related("version__document", "person")
    ).first()
    if request is None:
        raise Http404
    version = request.version
    document = version.document
    if request.person_id == actor.pk:
        back = reverse("documents:to-read")
    elif selectors.reads_every_version(actor, document):
        back = reverse("documents:version-reading", args=[document.pk, version.pk])
    else:
        raise Http404
    title = f"{document.number} · Version {version.label} · {signoffs.name_of(request.person)}"
    return history.Subject(request, title, back)


def _document_fields(document):
    # Use the team name as recorded when it became the owner. A directory rename creates no
    # document revision and must not change what an earlier revision displays.
    owner_name = (
        _document_events(document)
        .filter(after__owner_team=document.owner_team_id)
        .filter(
            Q(action="document.created")
            | Q(action="document.edited") & ~Q(before__owner_team=document.owner_team_id)
        )
        .order_by("-occurred_at", "-pk")
        .values_list("after__owner_team_name", flat=True)
        .first()
    )
    owner_ref = f"Team #{document.owner_team_id}"
    fields = {
        "Number": document.number,
        "Title": document.title,
        "Type": document.get_doc_type_display(),
        "Owner team": f"{owner_name} ({owner_ref})" if isinstance(owner_name, str) else owner_ref,
        "Review period (months)": document.review_months,
        "Retired from": document.retired_on,
    }
    # Preserve the exact field set (and fingerprint) of older revisions until a
    # laboratory is recorded. A later directory rename must not rewrite history.
    laboratory = (
        _document_events(document)
        .filter(
            Q(action="document.created")
            | Q(action="document.edited") & ~Q(before__laboratory=document.laboratory_id)
        )
        .filter(after__laboratory=document.laboratory_id)
        .order_by("-occurred_at", "-pk")
        .values_list("after__laboratory_name", flat=True)
        .first()
    )
    if document.laboratory_id is not None:
        reference = f"Laboratory #{document.laboratory_id}"
        fields["Performing laboratory"] = f"{laboratory} ({reference})" if laboratory else reference
    elif laboratory:
        fields["Performing laboratory"] = quality.WHOLE
    for version in Version.objects.filter(document=document):
        # The label can be reused after withdrawal, so the key also includes the version's ID.
        prefix = f"Version {version.label} (#{version.pk}) · "
        fields.update(
            (prefix + label, value)
            for label, value in {
                "Status": version.get_state_display(),
                "Change summary": version.change_summary,
                "Reading": version.reading_label,
                "File size (bytes)": version.size,
                "File type": version.content_type,
                "File checksum (SHA-256)": version.sha256,
                "Sent for approval at": version.submitted_at,
                "Withdrawn at": version.withdrawn_at,
                "Effective date set at": version.scheduled_at,
                "Effective from": version.effective_from,
                "Retired from": version.retired_on,
            }.items()
        )
    for review in Review.objects.filter(document=document).select_related("version"):
        prefix = f"Review #{review.pk} · "
        fields[prefix + "Version"] = f"{review.version.label} (#{review.version_id})"
        fields[prefix + "Outcome"] = review.get_outcome_display()
        fields[prefix + "Note"] = review.note
        fields[prefix + "Reviewed on"] = review.reviewed_on
    names = {
        assignment_id: name
        for assignment_id, name in _document_events(document)
        .filter(action="document.reading_assigned")
        .values_list("after__assignment", "after__name")
        if type(assignment_id) is int and isinstance(name, str)
    }
    for assignment in ReadingAssignment.objects.filter(document=document):
        prefix = f"Reading assignment #{assignment.pk} · "
        if assignment.role:
            target = assignment.get_role_display()
        else:
            reference = (
                f"Team #{assignment.team_id}"
                if assignment.team_id
                else f"Staff account #{assignment.person_id}"
            )
            name = names.get(assignment.pk)
            target = f"{name} ({reference})" if name else reference
        fields[prefix + "Assigned to"] = target
        fields[prefix + "Added at"] = assignment.added_at
        fields[prefix + "Removed at"] = assignment.removed_at
    return fields


def _request_fields(request):
    return {
        "Version": request.version.label,
        "Asked from": request.asked_on,
        "Acknowledged at": request.acknowledged_at,
    }


def _document_events(document):
    return AuditEvent.objects.filter(
        object_type="documents.document", object_id=str(document.pk), action__in=_DOCUMENT_EVENTS
    )


def _request_events(request):
    return AuditEvent.objects.filter(
        Q(
            object_type="documents.document",
            object_id=str(request.version.document_id),
            action=_ASKED,
            after__version=request.version_id,
            after__people__contains=[request.person_id],
        )
        | Q(object_type="documents.readingrequest", object_id=str(request.pk), action=_ACKNOWLEDGED)
    )


def _document_signatures(document):
    versions = Version.objects.filter(document=document).order_by()
    return SignOff.objects.filter(
        Q(pk__in=versions.values("approval_id"))
        | Q(pk__in=versions.values("rejection_id"))
        | Q(pk__in=Review.objects.filter(document=document).order_by().values("sign_off_id"))
        | Q(
            pk__in=ReadingRequest.objects.filter(version__document=document)
            .order_by()
            .values("sign_off_id")
        )
    )


def _document_signature_intact(document, signature):
    version = (
        Version.objects.filter(document=document)
        .select_related("document")
        .filter(Q(approval_id=signature.pk) | Q(rejection_id=signature.pk))
        .first()
    )
    if version is not None:
        return services.decision_intact(version, signature)
    review = (
        Review.objects.filter(document=document, sign_off_id=signature.pk)
        .select_related("version__document", "sign_off")
        .first()
    )
    if review is not None:
        return services.review_intact(review)
    request = (
        ReadingRequest.objects.filter(version__document=document, sign_off_id=signature.pk)
        .select_related("version__document", "sign_off")
        .first()
    )
    return request is not None and reading.acknowledgement_intact(request)


def _request_signatures(request):
    return SignOff.objects.filter(pk=request.sign_off_id)


def _request_signature_intact(request, signature):
    return signature.pk == request.sign_off_id and reading.acknowledgement_intact(request)


_LEGACY_DOCUMENT = {
    "number": "Number",
    "title": "Title",
    "owner_team_name": "Owner team",
    "laboratory_name": "Performing laboratory",
    "review_months": "Review period (months)",
    "retired_on": "Retired from",
}
_LEGACY_VERSION = {
    "label": "Label",
    "size": "File size (bytes)",
    "content_type": "File type",
    "sha256": "File checksum (SHA-256)",
    "needs_reading": "People need to read it",
    "effective_from": "Effective from",
}
_LEGACY_REVIEW = {"reviewed_on": "Reviewed on"}
_LEGACY_ASSIGNMENT = {"name": "Assigned to"}


def _legacy_values(payload, mapping, prefix=""):
    return {
        prefix + label: payload[key]
        for key, label in mapping.items()
        if key in payload and (payload[key] is None or type(payload[key]) in (str, bool, int))
    }


def _document_legacy(actor, document, event):
    before = event.before if isinstance(event.before, dict) else {}
    after = event.after if isinstance(event.after, dict) else {}
    if event.action.startswith("document.version_"):
        version_id = after.get("version", before.get("version"))
        if type(version_id) is not int:
            return {}, {}
        prefix = f"Version #{version_id} · "
        result = []
        for payload in (before, after):
            fields = _legacy_values(payload, _LEGACY_VERSION, prefix)
            state = payload.get("state")
            if isinstance(state, str) and state in VersionState.values:
                fields[prefix + "Status"] = VersionState(state).label
            result.append(fields)
        return tuple(result)
    if event.action == "document.reviewed":
        review_id = after.get("review")
        if type(review_id) is not int:
            return {}, {}
        prefix = f"Review #{review_id} · "
        fields = _legacy_values(after, _LEGACY_REVIEW, prefix)
        outcome = after.get("outcome")
        if isinstance(outcome, str) and outcome in ReviewOutcome.values:
            fields[prefix + "Outcome"] = ReviewOutcome(outcome).label
        return {}, fields
    if event.action in ("document.reading_assigned", "document.reading_unassigned"):
        assignment_id = after.get("assignment", before.get("assignment"))
        if type(assignment_id) is not int:
            return {}, {}
        prefix = f"Reading assignment #{assignment_id} · "
        return (
            _legacy_values(before, _LEGACY_ASSIGNMENT, prefix),
            _legacy_values(after, _LEGACY_ASSIGNMENT, prefix),
        )
    result = []
    for payload in (before, after):
        fields = _legacy_values(payload, _LEGACY_DOCUMENT)
        doc_type = payload.get("doc_type")
        if isinstance(doc_type, str) and doc_type in DocumentType.values:
            fields["Type"] = DocumentType(doc_type).label
        result.append(fields)
    return tuple(result)


def _request_legacy(actor, request, event):
    if not isinstance(event.after, dict):
        return {}, {}
    mapping = (
        {"asked_on": "Asked from"} if event.action == _ASKED else {"signed_at": "Acknowledged at"}
    )
    return {}, _legacy_values(event.after, mapping)


def _document_reason(actor, document, event):
    return event.reason


ADAPTERS = {
    "document": history.Adapter(
        "Controlled document",
        _authorize_document,
        _document_fields,
        _document_events,
        signatures=_document_signatures,
        signature_intact=_document_signature_intact,
        legacy_fields=_document_legacy,
        legacy_reason=_document_reason,
    ),
    "document-reading": history.Adapter(
        "Document reading request",
        _authorize_request,
        _request_fields,
        _request_events,
        signatures=_request_signatures,
        signature_intact=_request_signature_intact,
        legacy_fields=_request_legacy,
    ),
}
