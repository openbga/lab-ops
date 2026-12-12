"""Schedule and run history follow their own readers' current scope."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history
from core.concurrency import _IN_OWN_READING
from core.models import AuditEvent, SignOff

from . import selectors

TEMPLATE_FAMILY = "checklist_template"
RUN_FAMILY = "checklist_run"


def _template_subject(actor, pk):
    template = get_object_or_404(history.locked(selectors.templates(actor)), pk=pk)
    return history.Subject(
        template,
        f"{template.number} · {template.title}",
        reverse("checklists:template", args=[pk]),
    )


def _run_subject(actor, pk):
    from .services import hold_team_access

    run = get_object_or_404(history.locked(selectors.runs(actor)), pk=pk)
    if not _IN_OWN_READING.get():
        hold_team_access(actor, run)
    return history.Subject(
        run, f"{run.number} · {run.template.title}", reverse("checklists:detail", args=[pk])
    )


def _definition(template):
    # Document and follow-up references are outside this record's read scope.
    fields = {
        "Template": template.number,
        "Title": template.title,
        "Assigned person ID": template.person_id,
        "Team ID": template.team_id,
        "Performing laboratory ID": template.laboratory_id,
    }
    for position, label in enumerate(template.items, 1):
        fields[f"Item {position}"] = label
    return fields


def _template_fields(template):
    return _definition(template) | {
        "Frequency": template.get_frequency_display(),
        "First due date": template.first_due_on,
        "Created by ID": template.created_by_id,
        "Created at": template.created_at,
        "Retired by ID": template.retired_by_id,
        "Retired at": template.retired_at,
        "Retirement reason": template.retirement_reason,
    }


def _run_fields(run):
    fields = _definition(run.template) | {
        "Run": run.number,
        "Due date": run.due_on,
        "Status": run.status,
        "Created by ID": run.created_by_id,
        "Created at": run.created_at,
        "Cancelled by ID": run.cancelled_by_id,
        "Cancelled at": run.cancelled_at,
        "Cancellation reason": run.cancel_reason,
        "Signature ID": run.sign_off_id,
    }
    for position, row in selectors.latest(run).items():
        prefix = f"Item {position} · "
        fields.update(
            {
                prefix + "Result": row.get_outcome_display(),
                prefix + "Comment": row.comment,
                prefix + "Recorded by ID": row.recorded_by_id,
                prefix + "Recorded at": row.recorded_at,
                prefix + "Correction reason": row.reason,
            }
        )
    return fields


def _events(record):
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower,
        object_id=str(record.pk),
        action__startswith="checklists.",
    )


def _signatures(run):
    return SignOff.objects.filter(pk=run.sign_off_id)


def _signature_intact(run, row):
    from .signing import signature_intact

    return signature_intact(run, row)


ADAPTERS = {
    TEMPLATE_FAMILY: history.Adapter(
        "Checklist template", _template_subject, _template_fields, _events
    ),
    RUN_FAMILY: history.Adapter(
        "Checklist run",
        _run_subject,
        _run_fields,
        _events,
        signatures=_signatures,
        signature_intact=_signature_intact,
    ),
}
