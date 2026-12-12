"""Optional team limit on staff ticket access, independent of location and category."""

from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from accounts.acting import hold_actor
from accounts.models import User
from accounts.roles import ALL_TEAMS_CAPABILITY, direct_grants, require_role
from core.audit import record_event
from desk.permissions import SUPERVISOR_ROLES
from region_access.models import hold_region_policy

from .models import TeamMembership, TeamPolicy

MAX_REASON = 2000
POLICY_CHANGED = "team.policy_changed"


def policy():
    return TeamPolicy.objects.filter(pk=1).first() or TeamPolicy()


@transaction.atomic
def set_policy(*, actor, is_enabled, expected_revision, reason):
    # Reuse the policy lock shared by all account gates, including notice delivery.
    # Take it exclusively before the administrator's gate, even for the first save.
    hold_region_policy(exclusive=True)
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_role(actor, "admin")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    if len(reason) > MAX_REASON:
        raise ValidationError({"reason": f"Keep the reason to {MAX_REASON:,} characters."})
    stored = policy()
    if stored.revision != expected_revision:
        raise ValidationError(
            "Team access changed. Reload and review the current setting before saving."
        )
    if not isinstance(is_enabled, bool):
        raise ValidationError({"is_enabled": "Choose On or Off."})
    if stored.is_enabled == is_enabled:
        raise ValidationError("Change the setting before saving.")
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


def policy_off():
    return Q(~Exists(TeamPolicy.objects.filter(pk=1, is_enabled=True)))


def across_teams(user_id):
    """A non-supervisor may cross teams while the setting is off or a grant is in force.

    Read both in the ticket statement, including for an outer account in a directory
    lookup. A grant never makes the holder a team member for a restricted category.
    """
    grant = {
        "permission__codename": ALL_TEAMS_CAPABILITY,
        "permission__content_type__app_label": "accounts",
    }
    return (
        policy_off()
        | Exists(direct_grants(user_id=user_id, **grant))
        | Exists(Group.permissions.through.objects.filter(group__user=user_id, **grant))
    )


def team_recipients(ticket):
    """Team limit on a queryset of users. Callers also check role, category and location."""
    supervisors = User.groups.through.objects.filter(
        user_id=OuterRef("pk"), group__name__in=("admin", *SUPERVISOR_ROLES)
    )
    members = TeamMembership.objects.filter(user_id=OuterRef("pk"), team_id=ticket.team_id)
    return across_teams(OuterRef("pk")) | Exists(supervisors) | Exists(members)
