"""History and exports use today's organization and assignment access."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history
from core.concurrency import _IN_OWN_READING
from core.models import AuditEvent

from . import selectors

FAMILY = "client_onboarding"


def _subject(actor, pk):
    if _IN_OWN_READING.get():
        run = get_object_or_404(selectors.runs(actor), pk=pk)
    else:
        run = selectors.locked_run(actor, pk)
    return history.Subject(
        run,
        f"{run.number} · {run.title}",
        reverse("checklists:onboarding-detail", args=[pk]),
    )


def _fields(run):
    fields = {
        "Checklist": run.number,
        "Client ID": run.client_id,
        "Purpose": run.get_purpose_display(),
        "Title": run.title,
        "Status": run.status,
        "Created by ID": run.created_by_id,
        "Created at": run.created_at,
        "Closed by ID": run.closed_by_id,
        "Closed at": run.closed_at,
        "Cancellation reason": run.cancellation_reason,
    }
    for step in run.steps.all():
        prefix = f"Step {step.position} · "
        fields.update(
            {
                prefix + "Name": step.label,
                prefix + "Assigned to ID": step.assignee_id,
                prefix + "Due date": step.due_on,
                prefix + "Result": step.get_outcome_display() or "Pending",
                prefix + "Comment": step.comment,
                prefix + "Recorded by ID": step.recorded_by_id,
                prefix + "Recorded at": step.recorded_at,
            }
        )
    return fields


def _events(run):
    return AuditEvent.objects.filter(
        object_type=run._meta.label_lower,
        object_id=str(run.pk),
        action__startswith="checklists.onboarding_",
    )


ADAPTERS = {FAMILY: history.Adapter("Client onboarding", _subject, _fields, _events)}
