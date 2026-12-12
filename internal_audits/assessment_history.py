"""One history per visit. Hide both link fields and link events while their module is off."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history
from core.models import AuditEvent
from core.modules import is_enabled

from . import assessment_selectors, assessment_services, services
from .models import ExternalFindingLink


def _authorize(actor, pk):
    assessment = get_object_or_404(
        history.locked(assessment_selectors.staff_assessments(actor)), pk=pk
    )
    services._current_actor(actor)
    assessment.show_links = is_enabled(services.NC_MODULE)
    return history.Subject(
        assessment, assessment.number, reverse("internal_audits:assessment-detail", args=[pk])
    )


def _fields(assessment):
    fields = {
        "Assessment number": assessment.number,
        "Visit type": assessment.get_kind_display(),
        "Assessing body": assessment.body,
        "Visit date": assessment.visited_on,
        "Performing laboratory ID": assessment.laboratory_id,
        "Created": assessment.created_at,
        "Created by ID": assessment.created_by_id,
    }
    for finding in assessment.findings.all():
        label = f"Finding F{finding.pk} · "
        fields.update(
            {
                label + "Reference": finding.reference,
                label + "Statement": finding.statement,
                label + "Due date": finding.due_on,
                label + "Owner ID": finding.owner_id,
                label + "Plan of correction": finding.plan,
                label + "Added": finding.created_at,
                label + "Added by ID": finding.created_by_id,
                label + "Completed": finding.completed_at,
                label + "Completed by ID": finding.completed_by_id,
                label + "Completion note": finding.completion_note,
                label + "Withdrawn": finding.withdrawn_at,
                label + "Withdrawn by ID": finding.withdrawn_by_id,
                label + "Withdrawal reason": finding.withdrawal_reason,
            }
        )
    for link in ExternalFindingLink.objects.filter(finding__assessment=assessment).select_related(
        "nonconformance", "capa"
    ):
        label = f"Link {link.pk} for finding F{link.finding_id} · "
        fields.update(
            {
                label + "Record": (link.nonconformance or link.capa).number,
                label + "Added": link.added_at,
                label + "Added by ID": link.added_by_id,
                label + "Removed": link.removed_at,
                label + "Removed by ID": link.removed_by_id,
                label + "Removal reason": link.removal_reason,
            }
        )
    return fields


def _events(assessment):
    return AuditEvent.objects.filter(
        object_type=assessment._meta.label_lower,
        object_id=str(assessment.pk),
        action__startswith="external_assessment.",
    )


def _project(actor, assessment, fields):
    if assessment.show_links:
        return fields
    return {key: value for key, value in fields.items() if not key.startswith("Link ")}


def _visible(actor, assessment, event):
    return assessment.show_links or event.action not in assessment_services.LINK_EVENTS


ADAPTERS = {
    assessment_services.FAMILY: history.Adapter(
        "External assessment",
        _authorize,
        _fields,
        _events,
        project=_project,
        visible_event=_visible,
    )
}
