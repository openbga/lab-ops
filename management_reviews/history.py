"""Manager-only record history for meetings and their individual actions."""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history
from core.models import AuditEvent

from .models import Action
from .selectors import visible_reviews

REVIEW_FAMILY = "management_review"
ACTION_FAMILY = "management_action"


def _review_subject(actor, pk):
    review = get_object_or_404(history.locked(visible_reviews(actor)), pk=pk)
    return history.Subject(review, review.number, reverse("management_reviews:detail", args=[pk]))


def _action_subject(actor, pk):
    # The parent register requires manager access. The action register also
    # gives owners access to their assignments, so cannot authorize history.
    actions = Action.objects.filter(review__in=visible_reviews(actor))
    action = get_object_or_404(history.locked(actions), pk=pk)
    return history.Subject(
        action, action.number, reverse("management_reviews:action-detail", args=[pk])
    )


def _review_fields(review):
    return {
        "Title": review.title,
        "Held on": review.held_on,
        "Period start": review.starts_on,
        "Period end": review.ends_on,
        "Participants": review.participants,
        "Minutes": review.minutes,
        "Decisions": review.decisions,
        "Created at": review.created_at,
        "Created by ID": review.created_by_id,
    }


def _action_fields(action):
    return {
        "Management review": action.review_number,
        "Description": action.description,
        "Owner ID": action.owner_id,
        "Due date": action.due_on,
        "Created at": action.created_at,
        "Created by ID": action.created_by_id,
        "Completed at": action.completed_at,
        "Completed by ID": action.completed_by_id,
        "Outcome": action.outcome,
        "Withdrawn at": action.withdrawn_at,
        "Withdrawn by ID": action.withdrawn_by_id,
        "Withdrawal reason": action.withdrawal_reason,
    }


def _events(record, *actions):
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower, object_id=str(record.pk), action__in=actions
    )


ADAPTERS = {
    REVIEW_FAMILY: history.Adapter(
        "Management review",
        _review_subject,
        _review_fields,
        lambda record: _events(record, "management_review.created", "management_review.corrected"),
    ),
    ACTION_FAMILY: history.Adapter(
        "Management review action",
        _action_subject,
        _action_fields,
        lambda record: _events(
            record,
            "management_action.created",
            "management_action.corrected",
            "management_action.completed",
            "management_action.outcome_corrected",
            "management_action.withdrawn",
        ),
    ),
}
