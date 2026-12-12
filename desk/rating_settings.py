"""One deployment-wide service rating setting, including before its first save."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from accounts.acting import hold_actor
from accounts.directory import is_unrestricted_admin
from core.audit import record_event

from .rating_models import RatingSettings

SETTINGS_LOCK = (19581, 0)
ACTION = "desk.rating_settings_changed"


def _hold(*, writing=False):
    if not connection.in_atomic_block:
        raise RuntimeError("Hold the service rating setting inside a transaction.")
    lock = "pg_advisory_xact_lock" if writing else "pg_advisory_xact_lock_shared"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {lock}(%s, %s)", SETTINGS_LOCK)


def hold_enabled():
    """A resolution or answer and a settings change must take turns."""
    _hold()
    return RatingSettings.objects.filter(enabled=True).exists()


def current(actor):
    if not is_unrestricted_admin(actor):
        raise PermissionDenied
    return RatingSettings.objects.first() or RatingSettings()


@transaction.atomic
def update(*, actor, expected_revision, enabled, reason):
    actor = hold_actor(actor)
    if not is_unrestricted_admin(actor):
        raise PermissionDenied
    _hold(writing=True)
    stored = current(actor)
    if type(expected_revision) is not int or stored.revision != expected_revision:
        raise ValidationError(
            "Service rating settings changed. Review the current setting and try again."
        )
    if type(enabled) is not bool:
        raise ValidationError("Choose whether to ask for service ratings.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "Explain why you are changing service ratings."})
    if stored.enabled == enabled:
        raise ValidationError("Change the setting before saving.")
    before = {"enabled": stored.enabled}
    stored.enabled = enabled
    stored.revision += 1
    stored.save()
    record_event(
        actor=actor,
        obj=stored,
        action=ACTION,
        before=before,
        after={"enabled": enabled},
        reason=reason,
    )
    return stored
