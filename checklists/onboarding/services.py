"""An organization has independent, manually started checklists. Each run owns its steps."""

from datetime import date

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import acting_change, try_hold_access
from accounts.models import User
from clients.permissions import require_client_manager
from core import history
from core.modules import lock_enabled
from jobs.locks import share_lock

from ..selectors import MODULE, staff
from ..services import _check_revision, created, save_run, text
from . import selectors
from .history import FAMILY
from .models import OnboardingRun, OnboardingStep, Purpose, StepOutcome


def _labels(labels):
    if not isinstance(labels, (list, tuple)) or not 1 <= len(labels) <= 30:
        raise ValidationError({"labels": "Enter between 1 and 30 steps."})
    names = [text("labels", label, 200) for label in labels]
    if any(len(label.splitlines()) > 1 for label in names):
        raise ValidationError({"labels": "Keep each step on one line."})
    if len({label.casefold() for label in names}) != len(names):
        raise ValidationError({"labels": "Give each step a different name."})
    return names


def _hold_assignee(assignee, due_on):
    """Take account locks before the client's, as the client directory does."""
    if type(due_on) is not date:
        raise ValidationError({"due_on": "Enter a valid date."})
    pk = assignee.pk if isinstance(assignee, User) else None
    if not try_hold_access([pk]):
        raise ValidationError({"assignee": "Someone is editing this account. Try again."})
    share_lock(User, [pk])
    return pk


def _assignee(actor, client, pk):
    person = selectors.people(actor, client).filter(pk=pk).first()
    if person is None:
        raise ValidationError(
            {"assignee": "Choose an active staff member who can read this organization."}
        )
    return person


def _actor(actor, *, manager=True):
    lock_enabled(MODULE)
    actor = staff(actor)
    if manager:
        require_client_manager(actor)
    return actor


@acting_change
@history.change
def start(*, actor, client, expected_revision, title, purpose, labels, assignee, due_on):
    actor = _actor(actor)
    pk = _hold_assignee(assignee, due_on)
    client = selectors.hold_client(actor, client.pk)
    _check_revision(client, expected_revision)
    if not client.is_active:
        raise ValidationError("You can only start a checklist for an active client organization.")
    if purpose not in Purpose.values:
        raise ValidationError({"purpose": "Choose a purpose."})
    names = _labels(labels)
    assignee = _assignee(actor, client, pk)
    run = OnboardingRun.objects.create(
        client=client, title=text("title", title, 160), purpose=purpose, created_by=actor
    )
    OnboardingStep.objects.bulk_create(
        [
            OnboardingStep(run=run, position=index, label=name, assignee=assignee, due_on=due_on)
            for index, name in enumerate(names, 1)
        ]
    )
    return created(actor, run, FAMILY, "onboarding_started")


def _open(actor, run, expected_revision):
    current = selectors.locked_run(actor, run.pk)
    _check_revision(current, expected_revision)
    if current.closed_at:
        raise ValidationError("This checklist is already closed.")
    history.track(FAMILY, current)
    return current


@acting_change
@history.change
def assign(*, actor, run, expected_revision, step, assignee, due_on, reason):
    actor = _actor(actor)
    pk = _hold_assignee(assignee, due_on)
    run = _open(actor, run, expected_revision)
    step = get_object_or_404(run.steps, pk=step.pk)
    if step.outcome:
        raise ValidationError("This step already has a result.")
    text("reason", reason)
    assignee = _assignee(actor, run.client, pk)
    if (step.assignee_id, step.due_on) == (assignee.pk, due_on):
        raise ValidationError("Change the assignee or due date before saving.")
    save_run(actor, run, "onboarding_assigned")
    step.assignee = assignee
    step.due_on = due_on
    step.save(update_fields=["assignee", "due_on"])
    return run


@acting_change
@history.change(automatic_reason="Recorded a step result.")
def record(*, actor, run, expected_revision, step, outcome, comment="", reason=""):
    actor = _actor(actor, manager=False)
    run = _open(actor, run, expected_revision)
    step = get_object_or_404(run.steps, pk=step.pk)
    if step.assignee_id != actor.pk:
        require_client_manager(actor)
    if outcome not in StepOutcome.values:
        raise ValidationError({"outcome": "Choose a result."})
    comment = text("comment", comment, required=outcome == StepOutcome.NA)
    reason = text("reason", reason, required=bool(step.outcome))
    if not step.outcome and reason:
        raise ValidationError({"reason": "Only a correction needs a reason."})
    if (step.outcome, step.comment) == (outcome, comment):
        raise ValidationError("Change the result or comment before saving a correction.")
    save_run(actor, run, "onboarding_corrected" if step.outcome else "onboarding_recorded")
    step.outcome = outcome
    step.comment = comment
    step.recorded_by = actor
    step.recorded_at = timezone.now()
    step.save(update_fields=["outcome", "comment", "recorded_by", "recorded_at"])
    return run


@acting_change
@history.change(automatic_reason="Finished the checklist.")
def finish(*, actor, run, expected_revision):
    actor = _actor(actor)
    run = _open(actor, run, expected_revision)
    if run.steps.filter(outcome="").exists():
        raise ValidationError("Record a result for each step before finishing the checklist.")
    run.closed_by = actor
    run.closed_at = timezone.now()
    return save_run(actor, run, "onboarding_finished")


@acting_change
@history.change
def cancel(*, actor, run, expected_revision, reason):
    actor = _actor(actor)
    run = _open(actor, run, expected_revision)
    run.cancellation_reason = text("reason", reason)
    run.closed_by = actor
    run.closed_at = timezone.now()
    return save_run(actor, run, "onboarding_cancelled")
