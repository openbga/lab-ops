"""Administrative changes to staff access by region and performing laboratory."""

from datetime import UTC

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from accounts import grant_ends
from accounts.acting import close_access, hold_actor
from accounts.roles import require_role
from core.audit import record_event
from core.concurrency import check_original_state
from core.lookups import role_holders
from locations.models import Region, hold_locations
from teams.models import TeamMembership

from .models import RegionGrant, RegionPolicy, hold_region_policy

MAX_REASON = 2000
POLICY_CHANGED = "region.policy_changed"
GRANTED = "region.granted"
END_CHANGED = "region.end_changed"
REVOKED = "region.revoked"


def policy():
    return RegionPolicy.objects.filter(pk=1).first() or RegionPolicy()


def uncovered_staff():
    """People who would have neither route to a ticket, including the administrator."""
    return (
        role_holders()
        .filter(
            ~Exists(TeamMembership.objects.filter(user_id=OuterRef("pk"))),
            ~Exists(RegionGrant.objects.in_force().filter(user_id=OuterRef("pk"))),
        )
        .order_by("username")
    )


def _admin(actor):
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_role(current, "admin")
    return current


def _reason(reason):
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    if len(reason) > MAX_REASON:
        raise ValidationError({"reason": f"Keep the reason to {MAX_REASON:,} characters."})
    return reason


@transaction.atomic
def set_policy(*, actor, is_enabled, expected_revision, reason):
    # Exclusive before the account gates. Account and membership changes and work that holds
    # an actor take this lock shared first, so the coverage check still holds at commit.
    hold_region_policy(exclusive=True)
    actor = _admin(actor)
    reason = _reason(reason)
    stored = policy()
    if stored.revision != expected_revision:
        raise ValidationError(
            "Region access changed. Reload and review the current setting before saving."
        )
    if not isinstance(is_enabled, bool):
        raise ValidationError({"is_enabled": "Choose On or Off."})
    if stored.is_enabled == is_enabled:
        raise ValidationError("Change the setting before saving.")
    if is_enabled and uncovered_staff().exists():
        raise ValidationError(
            "Give every active staff account a region or a team before turning region access on."
        )
    before = {"is_enabled": stored.is_enabled}
    stored.is_enabled = is_enabled
    stored.revision += 1
    stored.save()
    record_event(
        actor=actor,
        action=POLICY_CHANGED,
        obj=stored,
        before=before,
        after={"is_enabled": is_enabled},
        reason=reason,
    )
    return stored


def _hold_grant_accounts(actor, user_id):
    # Both gates in key order before any row, even if two administrators change each other.
    # Closing the recipient's gate also serializes the two mutually exclusive grant modes.
    close_access([getattr(actor, "pk", None), user_id])
    actor = _admin(actor)
    hold_locations()
    return actor


def _staff(user_id):
    account = role_holders().filter(pk=user_id).first()
    if account is None:
        raise ValidationError({"user": "Choose an active staff account."})
    return account


def _values(grant):
    return {
        "user_id": grant.user_id,
        "username": grant.user.username,
        "region_id": grant.region_id,
        "region_name": grant.region_name,
        "ends_at": grant_ends.iso(grant.ends_at),
        "last_day": str(grant_ends.last_day_of(grant.ends_at)) if grant.ends_at else None,
        "granted_by_id": grant.granted_by_id,
        "granted_at": grant_ends.iso(grant.granted_at),
    }


def _end(last_day, shown_day=None, stored=None):
    error = grant_ends.check_new_day(last_day, shown_day)
    if error:
        raise ValidationError({"last_day": error})
    # Match the representation PostgreSQL returns so the edit token is stable after reload.
    end = grant_ends.chosen_end(last_day, shown_day, stored)
    return end.astimezone(UTC) if end else None


@transaction.atomic
def add_grant(*, actor, user_id, region_id, reason, last_day=None):
    """The caller must explicitly pass None for a grant of every region."""
    actor = _hold_grant_accounts(actor, user_id)
    user = _staff(user_id)
    reason = _reason(reason)
    region = None
    if region_id is not None:
        region = Region.objects.filter(pk=region_id, is_active=True).first()
        if region is None:
            raise ValidationError({"region": "Choose an active region."})
    existing = set(
        RegionGrant.objects.current().filter(user=user).values_list("region_id", flat=True)
    )
    if region_id in existing:
        raise ValidationError(
            {"region": "This grant is already listed. Edit its last day to change it."}
        )
    if existing and (region_id is None or None in existing):
        raise ValidationError(
            {"region": "Remove the existing grants before switching to or from Every region."}
        )
    grant = RegionGrant.objects.create(
        user=user, granted_by=actor, region=region, ends_at=_end(last_day)
    )
    record_event(actor=actor, action=GRANTED, obj=grant, after=_values(grant), reason=reason)
    return grant


def _held_grant(actor, grant_id, user_id, original_state):
    actor = _hold_grant_accounts(actor, user_id)
    grant = (
        RegionGrant.objects.current()
        .select_related("region", "user")
        .select_for_update(of=("self",))
        .filter(pk=grant_id, user_id=user_id)
        .first()
    )
    if grant is None:
        raise ValidationError("This grant was removed. Reload Region access.")
    check_original_state(grant, original_state)
    return actor, grant


@transaction.atomic
def change_end(*, actor, grant_id, user_id, last_day, shown_day, original_state, reason):
    actor, grant = _held_grant(actor, grant_id, user_id, original_state)
    _staff(user_id)
    reason = _reason(reason)
    before = _values(grant)
    grant.ends_at = _end(last_day, shown_day, grant.ends_at)
    if _values(grant) == before:
        raise ValidationError({"last_day": "Change the last day before saving."})
    grant.save(update_fields=["ends_at"])
    record_event(
        actor=actor,
        action=END_CHANGED,
        obj=grant,
        before=before,
        after=_values(grant),
        reason=reason,
    )
    return grant


@transaction.atomic
def revoke_grant(*, actor, grant_id, user_id, original_state, reason):
    """Removal remains possible even after the account loses its staff role or is deactivated."""
    actor, grant = _held_grant(actor, grant_id, user_id, original_state)
    reason = _reason(reason)
    grant.revoked_at = timezone.now()
    grant.revoked_by = actor
    grant.save(update_fields=["revoked_at", "revoked_by"])
    record_event(actor=actor, action=REVOKED, obj=grant, before=_values(grant), reason=reason)
    return grant
