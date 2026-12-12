"""Both histories have the same scope as their current records."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from client_notices.models import notice_number
from core import history
from core.models import AuditEvent

from . import selectors


def _disruption(actor, pk):
    rows = selectors.disruptions(actor).select_related("notice__withdrawal")
    row = get_object_or_404(history.locked(rows), pk=pk)
    return history.Subject(row, row.number, reverse("continuity:detail", args=[pk]))


def _exercise(actor, pk):
    row = get_object_or_404(history.locked(selectors.exercises(actor)), pk=pk)
    return history.Subject(row, row.number, reverse("continuity:exercise", args=[pk]))


def _disruption_fields(row):
    return {
        "Disruption": row.number,
        "Title": row.title,
        "Service": row.get_kind_display(),
        "Started at": row.started_at,
        "Ended at": row.ended_at,
        "What was affected": row.affected,
        "Actions taken": row.actions,
        "Client notice": notice_number(row.notice_id) if row.notice_id else None,
        "Created by ID": row.created_by_id,
        "Created at": row.created_at,
    }


def _exercise_fields(row):
    return {
        "Exercise": row.number,
        "Exercise date": row.occurred_on,
        "Scenario": row.scenario,
        "Lessons learned": row.lessons,
        "Created by ID": row.created_by_id,
        "Created at": row.created_at,
    }


def _events(row):
    return AuditEvent.objects.filter(
        object_type=row._meta.label_lower,
        object_id=str(row.pk),
        action__startswith="continuity.",
    )


ADAPTERS = {
    "disruption": history.Adapter("Service disruption", _disruption, _disruption_fields, _events),
    "continuity-exercise": history.Adapter(
        "Continuity exercise", _exercise, _exercise_fields, _events
    ),
}
