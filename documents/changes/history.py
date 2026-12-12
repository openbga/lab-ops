"""Plan corrections, the approval and final disposition in one attributed history."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history, modules
from core.concurrency import _IN_OWN_READING
from core.models import AuditEvent, SignOff

from . import selectors, signing
from .models import ChangeState

_EVIDENCE = "Training evidence "


def _authorize(actor, pk):
    change = get_object_or_404(history.locked(selectors.records(actor)), pk=pk)
    selectors.require_manager(actor)
    change._evidence_labels = {}
    if change.state == ChangeState.CLOSED and modules.is_enabled("training"):
        try:
            if not _IN_OWN_READING.get():
                modules.lock_enabled("training")
        except modules.ModuleOff:
            pass
        else:
            plan = selectors.current_plan(change)
            change._evidence_labels = {
                str(need.evidence_id): (
                    f"Training record {need.evidence.record_id}, revision {need.evidence.number}"
                )
                for need in plan.training.select_related("evidence")
                if need.evidence_id
            }
    return history.Subject(change, change.number, reverse("documents:changes:detail", args=[pk]))


def _fields(change):
    plan = selectors.current_plan(change)
    fields = {
        "Number": change.number,
        "Status": change.get_state_display(),
        "Created by ID": change.created_by_id,
        "Created at": change.created_at,
        "Plan number": plan.number,
        "Plan author ID": plan.created_by_id,
        "Plan saved at": plan.created_at,
        "Title": plan.title,
        "Description": plan.description,
        "Reason for change": plan.rationale,
        "Impact": plan.impact,
        "Approver ID": plan.approver_id,
        "Effective date": plan.effective_on,
        "Planned deviation": plan.deviation,
        "Justification": plan.justification,
        "Scope limit": plan.scope_limit,
        "End date": plan.ends_on,
        "Approval signature ID": change.approval_id,
        "Closed by ID": change.closed_by_id,
        "Closed at": change.closed_at,
        "Closure date": change.closed_on,
        "Completion note": change.completion_note,
        "Withdrawn by ID": change.withdrawn_by_id,
        "Withdrawn at": change.withdrawn_at,
        "Withdrawal reason": change.withdrawal_reason,
    }
    for index, item in enumerate(plan.documents.select_related("version"), 1):
        fields[f"Document {index}"] = f"{item.number} · {item.title}"
        if item.version_id:
            fields[f"Document {index} version"] = f"{item.version.label} (#{item.version_id})"
    for index, need in enumerate(plan.training.all(), 1):
        fields[f"Training topic {index}"] = need.topic
        if need.evidence_id:
            fields[f"{_EVIDENCE}{index}"] = need.evidence_id
    return fields


def _project(actor, change, fields):
    # The proposed topics belong to the change. A training revision belongs to Training.
    for key in list(fields):
        if key.startswith(_EVIDENCE):
            label = change._evidence_labels.get(fields.pop(key))
            if label:
                fields[key] = label
    return fields


def _events(change):
    return AuditEvent.objects.filter(
        object_type=change._meta.label_lower,
        object_id=str(change.pk),
        action__startswith="documents.change_",
    )


def _signatures(change):
    return SignOff.objects.filter(pk=change.approval_id)


ADAPTERS = {
    "change_control": history.Adapter(
        "Change control",
        _authorize,
        _fields,
        _events,
        signatures=_signatures,
        signature_intact=signing.signature_intact,
        project=_project,
    )
}
