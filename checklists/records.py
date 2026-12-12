"""Results are append-only. Changing an answer leaves its earlier entries and links intact."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.acting import acting_change
from core import history

from . import selectors, services
from .models import ItemResult, Outcome


def require_open(run):
    if run.sign_off_id or run.cancelled_at:
        raise ValidationError("This run has already been signed or cancelled.")


@acting_change
@history.change(automatic_reason="Recorded an item result.")
def record_result(*, actor, run, expected_revision, position, outcome, comment="", reason=""):
    actor, run = services.lock_run(actor, run, expected_revision)
    require_open(run)
    if type(position) is not int or not 1 <= position <= len(run.template.items):
        raise ValidationError("Choose an item on this run.")
    if outcome not in Outcome.values:
        raise ValidationError({"outcome": "Choose a result."})
    comment = services.text("comment", comment, required=outcome != Outcome.DONE)
    previous = run.results.filter(position=position).order_by("-pk").first()
    reason = services.text("reason", reason, required=previous is not None)
    if previous and (previous.outcome, previous.comment) == (outcome, comment):
        raise ValidationError("Change the result or comment before saving a correction.")
    if not previous and reason:
        raise ValidationError({"reason": "Only a correction needs a reason."})
    result = ItemResult.objects.create(
        run=run,
        position=position,
        outcome=outcome,
        comment=comment,
        reason=reason,
        recorded_by=actor,
    )
    services.save_run(actor, run, "result_corrected" if previous else "result_recorded")
    return result


@acting_change
@history.change
def cancel(*, actor, run, expected_revision, reason):
    actor, run = services.lock_run(actor, run, expected_revision)
    if not selectors.can_manage(actor):
        raise PermissionDenied
    require_open(run)
    run.cancel_reason = services.text("reason", reason)
    run.cancelled_by = actor
    run.cancelled_at = timezone.now()
    return services.save_run(actor, run, "run_cancelled")
