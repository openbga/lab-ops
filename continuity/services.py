"""Save each disruption or exercise together with its reason, history and audit event."""

from datetime import UTC, date, datetime

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import acting_change
from client_notices.models import Notice
from core import history
from core.audit import record_event
from core.modules import lock_enabled

from . import selectors
from .models import Disruption, Exercise, Kind


def _text(field, value, limit=2000):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError({field: "This field is required."})
    value = value.strip()
    if len(value) > limit or "\x00" in value:
        raise ValidationError({field: f"Enter valid text of up to {limit} characters."})
    return value


def _instant(field, value, now):
    if not isinstance(value, datetime) or timezone.is_naive(value):
        raise ValidationError({field: "Enter a valid date and time."})
    # Compare actual instants, including when the clocks go back.
    try:
        instant = value.astimezone(UTC)
    except OverflowError:
        raise ValidationError({field: "Enter a valid date and time."}) from None
    if instant.astimezone(value.tzinfo) != value:
        raise ValidationError({field: "Enter a valid date and time."})
    if instant > now:
        raise ValidationError({field: "Enter a date and time that is not in the future."})
    return instant


def _disruption(actor, /, *, title, kind, started_at, ended_at, affected, actions, notice):
    if kind not in Kind.values:
        raise ValidationError({"kind": "Choose Outage or Limited service."})
    now = timezone.now()
    started_at = _instant("started_at", started_at, now)
    if ended_at is not None:
        ended_at = _instant("ended_at", ended_at, now)
        if ended_at <= started_at:
            raise ValidationError({"ended_at": "Enter a time after the start."})
    if notice is not None:
        pk = notice.pk if isinstance(notice, Notice) else None
        notice = selectors.notices(actor).filter(pk=pk).first()
        if notice is None:
            raise ValidationError({"notice": "Choose a posted client notice."})
    return {
        "title": _text("title", title, 160),
        "kind": kind,
        "started_at": started_at,
        "ended_at": ended_at,
        "affected": _text("affected", affected),
        "actions": _text("actions", actions),
        "notice": notice,
    }


def _exercise(*, occurred_on, scenario, lessons):
    today = timezone.localdate(timezone=timezone.get_default_timezone())
    if type(occurred_on) is not date or occurred_on > today:
        raise ValidationError({"occurred_on": "Enter today or an earlier date."})
    return {
        "occurred_on": occurred_on,
        "scenario": _text("scenario", scenario, 1000),
        "lessons": _text("lessons", lessons),
    }


def _manager(actor):
    lock_enabled(selectors.MODULE)
    return selectors.require_manager(actor)


def _lock(rows, pk, expected_revision, reason):
    row = get_object_or_404(rows.select_for_update(), pk=pk)
    if type(expected_revision) is not int or expected_revision != row.revision:
        raise ValidationError("This record changed after you opened it. Reload it before saving.")
    _text("reason", reason)
    return row


def _advance(actor, row, family, action, details):
    if all(getattr(row, field) == value for field, value in details.items()):
        raise ValidationError("Change at least one detail before saving.")
    history.track(family, row)
    for field, value in details.items():
        setattr(row, field, value)
    row.revision += 1
    row.save()
    # The reason, like the record text, stays in the scoped history.
    record_event(
        actor=actor,
        obj=row,
        action=action,
        before={"revision": row.revision - 1},
        after={"revision": row.revision},
    )
    return row


@acting_change
@history.change
def create(*, actor, title, kind, started_at, ended_at=None, affected, actions, notice=None):
    actor = _manager(actor)
    details = _disruption(
        actor,
        title=title,
        kind=kind,
        started_at=started_at,
        ended_at=ended_at,
        affected=affected,
        actions=actions,
        notice=notice,
    )
    row = Disruption.objects.create(created_by=actor, **details)
    history.track("disruption", row, created=True)
    record_event(
        actor=actor, obj=row, action="continuity.disruption_created", after={"revision": 1}
    )
    return row


@acting_change
@history.change
def edit(*, actor, disruption, expected_revision, reason, **details):
    actor = _manager(actor)
    row = _lock(selectors.disruptions(actor), disruption.pk, expected_revision, reason)
    for field in ("title", "kind", "started_at", "ended_at", "affected", "actions", "notice"):
        if field not in details:
            details[field] = getattr(row, field)
    return _advance(
        actor, row, "disruption", "continuity.disruption_edited", _disruption(actor, **details)
    )


@acting_change
@history.change
def record_exercise(*, actor, occurred_on, scenario, lessons):
    actor = _manager(actor)
    details = _exercise(occurred_on=occurred_on, scenario=scenario, lessons=lessons)
    row = Exercise.objects.create(created_by=actor, **details)
    history.track("continuity-exercise", row, created=True)
    record_event(actor=actor, obj=row, action="continuity.exercise_recorded", after={"revision": 1})
    return row


@acting_change
@history.change
def correct_exercise(*, actor, exercise, expected_revision, reason, **details):
    actor = _manager(actor)
    row = _lock(selectors.exercises(actor), exercise.pk, expected_revision, reason)
    for field in ("occurred_on", "scenario", "lessons"):
        if field not in details:
            details[field] = getattr(row, field)
    return _advance(
        actor, row, "continuity-exercise", "continuity.exercise_corrected", _exercise(**details)
    )
