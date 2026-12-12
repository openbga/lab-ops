"""Administrative records of external proficiency events and supplied evaluations."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import acting_change, try_hold_access
from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES, held_roles
from core import history
from core.audit import record_event, snapshot
from core.modules import lock_enabled, require_enabled
from desk.permissions import is_supervisor
from jobs.locks import share_lock
from locations import quality

from . import services
from .models import ProficiencyEvent, ProficiencyState, Severity, Source

STALE = "This event changed after you opened it. Reload it and review the latest details."
EVALUATED = "An evaluation has been recorded. Only the evaluation can be corrected."
UNSIGNED = "The analyst and director must both sign before evaluation."
STATES = dict(ProficiencyState.choices)


def filter_state(events, state):
    """Apply a validated state to an already authorized queryset."""
    if not state:
        return events
    return events.filter(
        {
            ProficiencyState.ANALYST: Q(analyst_sign_off=None),
            ProficiencyState.DIRECTOR: Q(analyst_sign_off__isnull=False, director_sign_off=None),
            ProficiencyState.EVALUATION: Q(director_sign_off__isnull=False, acceptable=None),
            ProficiencyState.ACCEPTABLE: Q(acceptable=True),
            ProficiencyState.UNACCEPTABLE: Q(acceptable=False),
        }[state]
    )


def _people():
    return human_accounts(User.objects.filter(is_active=True, client=None))


def analysts():
    return _people().filter(groups__name__in=ROLES).distinct().order_by("username")


def directors():
    return (
        _people().filter(groups__name__in=["supervisor", "admin"]).distinct().order_by("username")
    )


def can_manage(user):
    return directors().filter(pk=getattr(user, "pk", None)).exists()


def current_staff(actor):
    current = analysts().filter(pk=getattr(actor, "pk", None)).first()
    if current is None:
        raise PermissionDenied("Only active staff can access proficiency testing events.")
    return current


def staff_events(user):
    current_staff(user)
    require_enabled(services.MODULE)
    return ProficiencyEvent.objects.all()


def _require_manager(actor):
    if not is_supervisor(actor):
        raise PermissionDenied("A supervisor manages proficiency testing events.")


def hold_participants(analyst, director):
    """Check the assigned people, keeping their roles and names stable through commit.

    The actor and possibly the event are already locked. Never queue behind
    a pending access change when taking the additional accounts' gates.
    """
    first, second = getattr(analyst, "pk", None), getattr(director, "pk", None)
    if not try_hold_access([first, second]):
        raise ValidationError("Someone is editing an assigned account. Try again.")
    share_lock(User, [first, second])
    people = _people().in_bulk([first, second])
    analyst, director = people.get(first), people.get(second)
    if not analyst or not held_roles(analyst).intersection(ROLES):
        raise ValidationError({"analyst": "Choose an active staff member as the analyst."})
    if not director or "supervisor" not in held_roles(director):
        raise ValidationError({"director": "Choose an active supervisor as the director."})
    if first == second:
        raise ValidationError({"director": "Choose a director other than the analyst."})
    return analyst, director


def lock_event(actor, event, expected_revision, *, evaluating=False):
    """Common lock and revision boundary, including for both sign-offs."""
    current_staff(actor)
    lock_enabled(services.MODULE)
    if evaluating:
        # An evaluation may raise a nonconformance. Hold this before any record.
        services._hold_watches()
    event = get_object_or_404(ProficiencyEvent.objects.select_for_update(), pk=event.pk)
    actor = current_staff(actor)
    if type(expected_revision) is not int or expected_revision != event.revision:
        raise ValidationError(STALE)
    history.track("proficiency", event)
    return event, actor


def _save_event(actor, event, action, before, reason=""):
    """Save a tracked, locked event and its audit evidence in the caller's change."""
    event.revision += 1
    event.save()
    record_event(
        actor=actor, obj=event, action=action, before=before, after=snapshot(event), reason=reason
    )
    return event


def _details(program, reference, due_on, analyst, director, laboratory, current_id=None):
    if type(due_on) is not date:
        raise ValidationError({"due_on": "Enter the due date."})
    analyst, director = hold_participants(analyst, director)
    return {
        "program": services._text(program, "program", "A program", 160),
        "reference": services._text(reference, "reference", "An external reference", 100),
        "due_on": due_on,
        "analyst": analyst,
        "director": director,
        "laboratory": quality.resolve_laboratory(laboratory, current_id=current_id),
    }


@acting_change
@history.change
def create_event(*, actor, program, reference, due_on, analyst, director, laboratory=None):
    lock_enabled(services.MODULE)
    actor = current_staff(actor)
    _require_manager(actor)
    details = _details(program, reference, due_on, analyst, director, laboratory)
    event = ProficiencyEvent.objects.create(created_by=actor, **details)
    history.track("proficiency", event, created=True)
    record_event(actor=actor, obj=event, action="proficiency.created", after=snapshot(event))
    return event


@acting_change
@history.change
def update_event(
    *,
    actor,
    event,
    expected_revision,
    program,
    reference,
    due_on,
    analyst,
    director,
    laboratory,
    reason,
):
    event, actor = lock_event(actor, event, expected_revision)
    _require_manager(actor)
    if event.acceptable is not None:
        raise ValidationError(EVALUATED)
    reason = services._reason(reason)
    before = snapshot(event)
    details = _details(
        program, reference, due_on, analyst, director, laboratory, event.laboratory_id
    )
    for field, value in details.items():
        setattr(event, field, value)
    if before == snapshot(event):
        raise ValidationError("Change at least one event detail before saving.")
    event.analyst_sign_off = event.director_sign_off = None
    return _save_event(actor, event, "proficiency.updated", before, reason)


def _open_nonconformance(actor, event, severity):
    if severity not in Severity.values:
        raise ValidationError({"severity": "Choose the severity for the new nonconformance."})
    try:
        event.laboratory = quality.resolve_laboratory(
            quality.UNCHANGED, current_id=event.laboratory_id
        )
    except ValidationError as exc:
        raise ValidationError(exc.messages) from exc
    return services.raise_nonconformance(
        actor=actor,
        title=f"Unacceptable proficiency result for {event.number}",
        description=f"An unacceptable result was recorded for proficiency event {event.number}.",
        source=Source.PROFICIENCY,
        severity=severity,
        laboratory=quality.active_laboratory(event),
    )


@acting_change
@history.change(automatic_reason="Record the supplied proficiency evaluation.")
def evaluate(
    *, actor, event, expected_revision, score, acceptable, evaluation, severity="", reason=""
):
    from .proficiency_signing import signatures_intact

    event, actor = lock_event(actor, event, expected_revision, evaluating=True)
    _require_manager(actor)
    if not event.director_sign_off_id:
        raise ValidationError(UNSIGNED)
    if not signatures_intact(event):
        raise ValidationError("The event signatures could not be verified.")
    correcting = event.acceptable is not None
    reason = services._reason(reason, required=correcting)
    if type(acceptable) is not bool:
        raise ValidationError({"acceptable": "Choose whether the result was acceptable."})
    before = snapshot(event)
    if not isinstance(score, str) or not score.strip() or len(score) > 80:
        raise ValidationError({"score": "Enter the supplied score in up to 80 characters."})
    event.score = score
    event.evaluation = services.kept_text(
        services._text(evaluation, "evaluation", "An evaluation"), event.evaluation
    )
    event.acceptable = acceptable
    if before == snapshot(event):
        raise ValidationError("Change at least one evaluation detail before saving.")
    if not acceptable and not event.nonconformance_id:
        event.nonconformance = _open_nonconformance(actor, event, severity)
    event.evaluated_by, event.evaluated_at = actor, timezone.now()
    action = "proficiency.evaluation_corrected" if correcting else "proficiency.evaluated"
    return _save_event(actor, event, action, before, reason)
