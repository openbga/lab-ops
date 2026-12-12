"""Only an administrator with access to every region may set the schedule."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.acting import hold_actor
from accounts.directory import human_accounts
from accounts.models import User
from core.audit import record_event
from region_access.scope import unrestricted_regions

from .models import ReminderPolicy


def can_manage(user):
    return bool(
        user
        and user.is_authenticated
        and user.pk
        and human_accounts(User.objects.all())
        .filter(
            unrestricted_regions(user),
            pk=user.pk,
            is_active=True,
            client_id=None,
            groups__name="admin",
        )
        .exists()
    )


def _require_admin(user):
    if not can_manage(user):
        raise PermissionDenied("This needs an administrator with access to every region.")


def current_policy(actor):
    _require_admin(actor)
    return ReminderPolicy.objects.filter(pk=1).first() or ReminderPolicy()


def _validate(ahead_days, repeat_days, reason):
    errors = {}
    if not isinstance(reason, str) or not reason.strip():
        errors["reason"] = "Give a reason for the change."
    elif len(reason.strip()) > 4000:
        errors["reason"] = "Keep the reason to 4,000 characters."
    if ahead_days is not None or repeat_days is not None:
        if type(ahead_days) is not int or not 0 <= ahead_days <= 365:
            errors["ahead_days"] = "Enter a whole number of days from 0 to 365."
        if type(repeat_days) is not int or not 1 <= repeat_days <= 365:
            errors["repeat_days"] = "Enter a whole number of days from 1 to 365."
    if errors:
        raise ValidationError(errors)


@transaction.atomic
def update_policy(*, actor, expected_revision, ahead_days, repeat_days, reason):
    actor = hold_actor(actor)
    _require_admin(actor)
    _validate(ahead_days, repeat_days, reason)
    policy, created = ReminderPolicy.objects.select_for_update().get_or_create(pk=1)
    if type(expected_revision) is not int or policy.revision != expected_revision:
        raise ValidationError(
            "The reminder settings changed. Reload and review them before saving."
        )
    before = {"ahead_days": policy.ahead_days, "repeat_days": policy.repeat_days}
    after = {"ahead_days": ahead_days, "repeat_days": repeat_days}
    if before == after:
        if created:
            transaction.set_rollback(True)
        return False
    policy.ahead_days = ahead_days
    policy.repeat_days = repeat_days
    policy.revision += 1
    policy.save(update_fields=["ahead_days", "repeat_days", "revision"])
    record_event(
        actor=actor,
        action="due.policy_changed",
        obj=policy,
        before=before,
        after=after,
        reason=reason.strip(),
    )
    return True
