"""Supervisor-managed indicators. The indicator revision covers all entries and reviews."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import acting_change, try_hold_access
from accounts.directory import human_accounts
from accounts.models import User
from core import history
from core.audit import record_event, snapshot
from core.models import LabModule
from core.modules import lock_enabled, require_enabled
from desk import services as desk
from desk.problem_reasons.models import CATEGORY_KEYS, ProblemReason
from jobs.locks import share_lock
from region_access.models import RegionGrant
from region_access.scope import policy_off

from . import services
from .indicator_models import (
    PERCENTAGES,
    Direction,
    Indicator,
    IndicatorReview,
    IndicatorValue,
    Measure,
)
from .indicator_periods import period_for, this_month

STALE = "This indicator changed after you opened it. Reload it and review the latest details."
RETIRED = "This indicator is retired."


def owners():
    """Only people who can read the whole register can take responsibility for an indicator."""
    grants = RegionGrant.objects.in_force().filter(region=None).values("user_id")
    people = human_accounts(
        User.objects.filter(is_active=True, client=None, groups__name__in=("supervisor", "admin"))
    )
    return people.filter(policy_off() | Q(pk__in=grants)).distinct().order_by("username")


def can_manage(user):
    return owners().filter(pk=getattr(user, "pk", None)).exists()


def _manager(user):
    actor = owners().filter(pk=getattr(user, "pk", None)).first()
    if actor is None:
        raise PermissionDenied(
            "Quality indicators require a supervisor with access to every region."
        )
    return actor


def visible_indicators(user):
    require_enabled(services.MODULE)
    actor = _manager(user)
    # An unevaluated queryset must not outlive the reader's access.
    return Indicator.objects.filter(
        Exists(owners().filter(pk=actor.pk)),
        Exists(LabModule.objects.filter(key=services.MODULE, is_enabled=True)),
    )


def problem_reasons():
    return ProblemReason.objects.select_related("category").filter(
        retired_at=None,
        category__is_active=True,
        category__parent__is_active=True,
        category__is_restricted=False,
        category__key__in=CATEGORY_KEYS,
    )


def _reason_selection(measure, selected):
    if measure != Measure.PROBLEMS:
        if selected is not None:
            raise ValidationError(
                {"problem_reason": "Leave the problem reason empty for this measure."}
            )
        return None
    if isinstance(selected, ProblemReason) and selected.pk:
        # Ticket changes also hold the category before its reason.
        try:
            desk._check_category(selected.category, portal=False)
        except ValidationError as error:
            raise ValidationError({"problem_reason": "Choose a current problem reason."}) from error
        share_lock(ProblemReason, [selected.pk])
        current = (
            problem_reasons()
            .filter(pk=selected.pk, category_id=selected.category_id, revision=selected.revision)
            .first()
        )
        if current:
            return current
    raise ValidationError({"problem_reason": "Choose a current problem reason."})


def _details(name, definition, owner):
    pk = getattr(owner, "pk", None)
    if not try_hold_access([pk]):
        raise ValidationError({"owner": "Someone is editing this account. Try again."})
    share_lock(User, [pk])
    owner = owners().filter(pk=pk).first()
    if owner is None:
        raise ValidationError({"owner": "Choose an active supervisor with access to every region."})
    return {
        "name": services._text(name, "name", "A name", 160),
        "definition": services._text(definition, "definition", "A definition", 2000),
        "owner": owner,
    }


def _decimal(model, field, value):
    if isinstance(value, (float, bool)):
        raise ValidationError({field: "Enter an exact decimal number."})
    try:
        return model._meta.get_field(field).clean(value, None)
    except ValidationError as error:
        raise ValidationError({field: error}) from error


@acting_change
@history.change
def create_indicator(
    *,
    actor,
    name,
    definition,
    owner,
    starts_on,
    review_months,
    measure,
    direction,
    target,
    unit="",
    problem_reason=None,
):
    lock_enabled(services.MODULE)
    actor = _manager(actor)
    if type(starts_on) is not date or starts_on.day != 1 or starts_on > this_month():
        raise ValidationError({"starts_on": "Choose the current month or an earlier month."})
    if type(review_months) is not int or not 1 <= review_months <= 12:
        raise ValidationError({"review_months": "Choose an interval of 1 to 12 months."})
    services._choice(measure, Measure, "measure", "Choose a measure.")
    services._choice(direction, Direction, "direction", "Choose a target direction.")
    target = _decimal(Indicator, "target", target)
    if measure in PERCENTAGES:
        if not 0 <= target <= 100:
            raise ValidationError({"target": "Enter a percentage between 0 and 100."})
    elif measure != Measure.MANUAL and (target < 0 or target != target.to_integral_value()):
        raise ValidationError({"target": "Enter a whole number of zero or more."})
    unit = services._text(unit, "unit", "A unit", 40, required=measure == Measure.MANUAL)
    if unit and measure != Measure.MANUAL:
        raise ValidationError({"unit": "Leave the unit empty for this measure."})

    indicator = Indicator.objects.create(
        created_by=actor,
        starts_on=starts_on,
        review_months=review_months,
        measure=measure,
        direction=direction,
        target=target,
        unit=unit,
        problem_reason=_reason_selection(measure, problem_reason),
        **_details(name, definition, owner),
    )
    history.track("indicator", indicator, created=True)
    record_event(actor=actor, obj=indicator, action="indicator.created", after=snapshot(indicator))
    return indicator


def _lock(actor, indicator, expected_revision):
    lock_enabled(services.MODULE)
    _manager(actor)
    indicator = get_object_or_404(Indicator.objects.select_for_update(), pk=indicator.pk)
    actor = _manager(actor)
    if type(expected_revision) is not int or expected_revision != indicator.revision:
        raise ValidationError(STALE)
    return actor, indicator


def _save_definition(actor, indicator, reason, changes, action):
    if indicator.retired_at is not None:
        raise ValidationError(RETIRED)
    reason = services._text(reason, "reason", "A reason", 2000)
    history.track("indicator", indicator)
    before = snapshot(indicator)
    for key, value in changes.items():
        setattr(indicator, key, value)
    if before == snapshot(indicator):
        raise ValidationError("Change at least one detail before saving.")
    indicator.revision += 1
    indicator.save()
    record_event(
        actor=actor,
        obj=indicator,
        action=action,
        before=before,
        after=snapshot(indicator),
        reason=reason,
    )
    return indicator


@acting_change
@history.change
def update_indicator(*, actor, indicator, expected_revision, name, definition, owner, reason):
    actor, indicator = _lock(actor, indicator, expected_revision)
    return _save_definition(
        actor, indicator, reason, _details(name, definition, owner), "indicator.changed"
    )


@acting_change
@history.change
def retire_indicator(*, actor, indicator, expected_revision, reason):
    actor, indicator = _lock(actor, indicator, expected_revision)
    return _save_definition(
        actor, indicator, reason, {"retired_at": timezone.now()}, "indicator.retired"
    )


def _completed_period(indicator, month, *, review):
    try:
        period = period_for(indicator, month)
    except ValueError as error:
        raise ValidationError("Choose a month on this indicator's schedule.") from error
    if review:
        if month != period.start or not period.complete(this_month()):
            raise ValidationError("Choose the start of a completed review period.")
    elif month >= this_month():
        raise ValidationError("Choose a completed month.")
    return period


def _save_entry(actor, entry, family, changes, reason):
    """Entries have individual histories. Every save also invalidates open indicator forms."""
    created = entry.pk is None
    reason = services._text(reason, "reason", "A reason", 2000, required=not created)
    before = None
    if not created:
        if all(getattr(entry, key) == value for key, value in changes.items()):
            raise ValidationError("Change at least one detail before saving.")
        history.track(family, entry)
        before = snapshot(entry)
        entry.revision += 1
    for key, value in changes.items():
        setattr(entry, key, value)
    entry.recorded_by = actor
    entry.recorded_at = timezone.now()
    entry.save()
    if created:
        history.track(family, entry, created=True)
    indicator = entry.indicator
    indicator.revision += 1
    indicator.save(update_fields=["revision"])
    action = f"{family}.recorded" if created else f"{family}.corrected"
    record_event(
        actor=actor, obj=entry, action=action, before=before, after=snapshot(entry), reason=reason
    )
    return entry


@acting_change
@history.change
def record_value(*, actor, indicator, expected_revision, month, value, note, reason=""):
    actor, indicator = _lock(actor, indicator, expected_revision)
    if indicator.measure != Measure.MANUAL:
        raise ValidationError("This indicator calculates its own figures.")
    _completed_period(indicator, month, review=False)
    entry = indicator.values.select_for_update().filter(month=month).first()
    if entry is None:
        entry = IndicatorValue(indicator=indicator, month=month)
    changes = {
        "value": _decimal(IndicatorValue, "value", value),
        "note": services._text(note, "note", "A note", 2000),
    }
    return _save_entry(actor, entry, "indicator_value", changes, reason)


@acting_change
@history.change
def record_review(*, actor, indicator, expected_revision, period_start, action, reason=""):
    actor, indicator = _lock(actor, indicator, expected_revision)
    period = _completed_period(indicator, period_start, review=True)
    entry = indicator.reviews.select_for_update().filter(period_start=period.start).first()
    if entry is None:
        entry = IndicatorReview(
            indicator=indicator, period_start=period.start, period_end=period.end
        )
    changes = {"action": services._text(action, "action", "A decision")}
    return _save_entry(actor, entry, "indicator_review", changes, reason)
