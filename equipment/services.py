"""One locked revision covers an asset, both next dates and all its events."""

import re
from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import acting_change, try_hold_access
from accounts.models import User
from core import history
from core.audit import record_event
from core.modules import lock_enabled
from jobs.locks import share_lock
from locations.quality import resolve_laboratory

from . import selectors
from .models import NUMBER_PATTERN, Asset, Event, Kind


def _text(field, value, limit=2000, *, required=True):
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValidationError({field: "This field is required."})
    value = value.strip()
    if len(value) > limit or "\x00" in value:
        raise ValidationError({field: f"Enter valid text of up to {limit} characters."})
    return value


def _date(field, value):
    if value is not None and type(value) is not date:
        raise ValidationError({field: "Enter a valid date."})
    return value


def _custodian(person):
    pk = person.pk if isinstance(person, User) else None
    if not try_hold_access([pk]):
        raise ValidationError({"custodian": "Someone is editing this account. Try again."})
    share_lock(User, [pk])
    current = selectors.people().filter(pk=pk).first()
    if current is None:
        raise ValidationError({"custodian": "Choose an active staff member."})
    return current


def _details(
    current_id,
    /,
    *,
    tag,
    name,
    custodian,
    laboratory=None,
    location="",
    manufacturer="",
    model="",
    serial_number="",
    calibration_due_on=None,
    maintenance_due_on=None,
):
    tag = _text("tag", tag, 64)
    if len(tag.splitlines()) > 1 or re.fullmatch(NUMBER_PATTERN, tag, re.IGNORECASE):
        raise ValidationError({"tag": "Enter a single line different from an equipment number."})
    return {
        "tag": tag,
        "name": _text("name", name, 160),
        "custodian": _custodian(custodian),
        "laboratory": resolve_laboratory(laboratory, current_id=current_id),
        "location": _text("location", location, 160, required=False),
        "manufacturer": _text("manufacturer", manufacturer, 160, required=False),
        "model": _text("model", model, 160, required=False),
        "serial_number": _text("serial_number", serial_number, 160, required=False),
        "calibration_due_on": _date("calibration_due_on", calibration_due_on),
        "maintenance_due_on": _date("maintenance_due_on", maintenance_due_on),
    }


def _save(asset):
    try:
        with transaction.atomic():
            asset.save()
    except IntegrityError as error:
        if error.__cause__.diag.constraint_name == "equipment_tag_unique":
            raise ValidationError({"tag": "This tag is already in use."}) from error
        raise


def _lock(actor, asset, expected_revision, *, event=False):
    lock_enabled(selectors.MODULE)
    actor = selectors.staff(actor)
    asset = get_object_or_404(selectors.assets(actor).select_for_update(), pk=asset.pk)
    if not (event and actor.pk == asset.custodian_id) and not selectors.can_manage(actor):
        raise PermissionDenied
    if type(expected_revision) is not int or expected_revision != asset.revision:
        raise ValidationError(
            "This equipment changed after you opened it. Reload it before saving."
        )
    if asset.retired_at:
        raise ValidationError("This equipment is retired.")
    history.track("equipment", asset)
    return actor, asset


def _advance(actor, asset, action, *, reason="", event=None):
    previous = asset.revision
    asset.revision += 1
    _save(asset)
    after = {"revision": asset.revision}
    if event is not None:
        event.save()
        after["event"] = event.pk
    record_event(
        actor=actor,
        obj=asset,
        action=action,
        reason=reason,
        before={"revision": previous},
        after=after,
    )
    return asset


@acting_change
@history.change
def create(*, actor, tag, name, custodian, **details):
    lock_enabled(selectors.MODULE)
    actor = selectors.staff(actor)
    if not selectors.can_manage(actor):
        raise PermissionDenied
    asset = Asset(
        created_by=actor, **_details(None, tag=tag, name=name, custodian=custodian, **details)
    )
    _save(asset)
    history.track("equipment", asset, created=True)
    record_event(actor=actor, obj=asset, action="equipment.registered", after={"revision": 1})
    return asset


@acting_change
@history.change
def edit(*, actor, asset, expected_revision, reason, **details):
    actor, asset = _lock(actor, asset, expected_revision)
    reason = _text("reason", reason)
    for field in (
        "tag",
        "name",
        "custodian",
        "laboratory",
        "location",
        "manufacturer",
        "model",
        "serial_number",
        "calibration_due_on",
        "maintenance_due_on",
    ):
        if field not in details:
            details[field] = getattr(asset, field)
    changes = _details(asset.laboratory_id, **details)
    if all(getattr(asset, field) == value for field, value in changes.items()):
        raise ValidationError("Change at least one detail before saving.")
    for field, value in changes.items():
        setattr(asset, field, value)
    return _advance(actor, asset, "equipment.edited", reason=reason)


@acting_change
@history.change
def retire(*, actor, asset, expected_revision, reason):
    actor, asset = _lock(actor, asset, expected_revision)
    reason = _text("reason", reason)
    asset.retired_by = actor
    asset.retired_at = timezone.now()
    asset.retirement_reason = reason
    return _advance(actor, asset, "equipment.retired", reason=reason)


def _save_event(actor, event, occurred_on, note, next_due_on, reason=""):
    today = timezone.localdate(timezone=timezone.get_default_timezone())
    if type(occurred_on) is not date or occurred_on > today:
        raise ValidationError({"occurred_on": "Enter today or an earlier date."})
    _date("next_due_on", next_due_on)
    if next_due_on is not None and next_due_on <= occurred_on:
        raise ValidationError({"next_due_on": "Enter a date after the event date."})
    note = _text("note", note)
    asset = event.asset
    same_kind = asset.events.filter(kind=event.kind)
    due_field = f"{event.kind}_due_on"
    if event.pk:
        if (event.occurred_on, event.note, event.next_due_on) == (occurred_on, note, next_due_on):
            raise ValidationError("Change at least one event detail before saving a correction.")
        # A newer event or a separate edit of the schedule takes precedence.
        later = same_kind.filter(pk__gt=event.pk)
        if later.filter(occurred_on__lt=occurred_on).exists():
            raise ValidationError(
                {"occurred_on": "Keep the date on or before the next event of this type."}
            )
        if not later.exists() and getattr(asset, due_field) == event.next_due_on:
            setattr(asset, due_field, next_due_on)
        earlier = same_kind.filter(pk__lt=event.pk)
        event.revision += 1
        action = "equipment.event_corrected"
    else:
        setattr(asset, due_field, next_due_on)
        earlier = same_kind
        action = "equipment.event_recorded"
    if earlier.filter(occurred_on__gt=occurred_on).exists():
        raise ValidationError(
            {"occurred_on": "Keep the date on or after the previous event of this type."}
        )
    event.occurred_on, event.note, event.next_due_on = occurred_on, note, next_due_on
    _advance(actor, asset, action, reason=reason, event=event)
    return event


@acting_change
@history.change(automatic_reason="Recorded an equipment event.")
def record(*, actor, asset, expected_revision, kind, occurred_on, note, next_due_on=None):
    actor, asset = _lock(actor, asset, expected_revision, event=True)
    if kind not in Kind.values:
        raise ValidationError({"kind": "Choose an event type."})
    event = Event(asset=asset, recorded_by=actor, kind=kind)
    return _save_event(actor, event, occurred_on, note, next_due_on)


@acting_change
@history.change
def correct(*, actor, asset, expected_revision, event, reason, occurred_on, note, next_due_on=None):
    actor, asset = _lock(actor, asset, expected_revision, event=True)
    event = get_object_or_404(asset.events.select_for_update(), pk=event.pk)
    return _save_event(actor, event, occurred_on, note, next_due_on, _text("reason", reason))
