"""Change a schedule or a named hold together with its audit event.

Read helpers operate on a category or canonical target already authorized in the
caller's reading. A write resolves the record again under its owner's locks.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import CharField, OuterRef, Subquery
from django.db.models.functions import Cast, Coalesce

from accounts.acting import hold_actor
from accounts.directory import human_accounts, is_unrestricted_admin
from accounts.models import User
from core.audit import record_event

from . import catalog
from .models import MAX_PERIODS, HoldChange, ReviewPeriod

can_manage_periods = is_unrestricted_admin


def require_admin(actor):
    current = human_accounts(
        User.objects.filter(
            pk=getattr(actor, "pk", None), is_active=True, client=None, groups__name="admin"
        )
    ).first()
    if current is None:
        raise PermissionDenied
    return current


def period_history(category):
    return (
        ReviewPeriod.objects.filter(category=category).select_related("actor").order_by("-revision")
    )


def current_periods():
    latest = ReviewPeriod.objects.order_by("category", "-revision").distinct("category")
    return {row.category: row for row in latest}


def period_for(category):
    return period_history(category).first()


def hold_history(source, record_id):
    return (
        HoldChange.objects.filter(source=source, record_id=record_id)
        .select_related("actor")
        .order_by("-revision")
    )


def hold_for(source, record_id):
    return hold_history(source, record_id).first()


def held_condition(source_key):
    """Match the newest revision only. Both integer and UUID keys use their canonical text."""
    history = hold_history(source_key, Cast(OuterRef("pk"), CharField()))
    return Coalesce(Subquery(history.values("held")[:1]), False)


_STALE = "This record changed. Reload and review the latest decision before saving."


def _check(current, expected_revision, reason):
    revision = current.revision if current else 0
    if type(expected_revision) is not int or expected_revision != revision:
        raise ValidationError(_STALE)
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000 or "\0" in reason:
        raise ValidationError({"reason": "Give a reason of at most 2,000 characters."})
    return reason.strip()


def _append(decision, action, summary):
    # Two editors can both see revision zero. Only one can insert the next revision
    # for this category or target, even when no earlier row exists to lock.
    try:
        decision.save(force_insert=True)
    except IntegrityError as error:
        if error.__cause__.diag.constraint_name in {
            "retention_period_revision",
            "retention_hold_revision",
        }:
            raise ValidationError(_STALE) from error
        raise
    # The free text and target belong only to the authorized history.
    record_event(actor=decision.actor, action=action, obj=decision, reason=summary)
    return decision


@transaction.atomic
def change_period(*, actor, category, amount, unit, reason, expected_revision):
    actor = hold_actor(actor)
    if not can_manage_periods(actor):
        raise PermissionDenied
    if not isinstance(category, str) or category not in catalog.CATEGORIES:
        raise ValidationError("Choose a record class.")
    current = period_for(category)
    reason = _check(current, expected_revision, reason)
    if amount is None:
        if unit != "":
            raise ValidationError({"amount": "Enter a duration or clear the unit."})
    elif not isinstance(unit, str) or unit not in MAX_PERIODS:
        raise ValidationError({"unit": "Choose days, months or years."})
    elif type(amount) is not int or not 1 <= amount <= MAX_PERIODS[unit]:
        raise ValidationError({"amount": f"Enter a whole number from 1 to {MAX_PERIODS[unit]:,}."})
    previous = (current.amount, current.unit) if current else (None, "")
    if previous == (amount, unit):
        raise ValidationError("Change the review period before saving.")
    decision = ReviewPeriod(
        actor=actor,
        category=category,
        amount=amount,
        unit=unit,
        revision=expected_revision + 1,
        reason=reason,
    )
    return _append(decision, "retention.period_changed", "Review period changed.")


@transaction.atomic
def change_hold(*, actor, source, record_id, held, expected_revision, reason):
    actor = hold_actor(actor)
    source, record = catalog.target(actor, source, record_id, lock=True)
    record_id = str(record.pk)
    current = hold_for(source.key, record_id)
    reason = _check(current, expected_revision, reason)
    if type(held) is not bool:
        raise ValidationError("Choose whether to place or release a hold.")
    if held == bool(current and current.held):
        raise ValidationError(
            "This record is already on hold." if held else "This record has no hold to release."
        )
    decision = HoldChange(
        actor=actor,
        source=source.key,
        record_id=record_id,
        held=held,
        revision=expected_revision + 1,
        reason=reason,
    )
    if held:
        return _append(decision, "retention.hold_placed", "Hold placed.")
    return _append(decision, "retention.hold_released", "Hold released.")
