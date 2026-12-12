"""Changes to teams and their members. Each locks the team, rechecks its revision where the form
carries one, and writes an attributed audit event in the same transaction. The admin role creates
and changes teams; admins and supervisors manage membership (docs/product.md "Roles and
capabilities")."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F
from django.utils.text import slugify

from accounts.acting import hold_actor
from accounts.roles import ROLES, has_role, require_role
from core.audit import record_event, snapshot
from locations.models import PerformingLaboratory, hold_locations, locations_enabled
from region_access.models import hold_region_policy

from .models import Team, TeamMembership

TEAM_FIELDS = ("name", "description", "is_active", "is_default", "laboratory")
MEMBERSHIP_ROLES = ("admin", "supervisor")


def can_manage_teams(user):
    return has_role(user, "admin")


def can_manage_members(user):
    return has_role(user, *MEMBERSHIP_ROLES)


def _unique_slug(name):
    base = slugify(name)[:50] or "team"
    slug, n = base, 2
    while Team.objects.filter(slug=slug).exists():
        slug, n = f"{base}-{n}", n + 1
    return slug


def _check_default(team):
    if team.is_default and not team.is_active:
        raise ValidationError({"is_active": "The default team must stay active."})


def _admin(actor):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_role(actor, "admin")
    hold_locations()
    return actor


def _check_laboratory(team):
    if not PerformingLaboratory.objects.filter(pk=team.laboratory_id, is_active=True).exists():
        raise ValidationError({"laboratory": "Choose an active performing laboratory."})


@transaction.atomic
def create_team(*, actor, name, description="", is_default=False, laboratory=None):
    actor = _admin(actor)
    if laboratory is None and locations_enabled():
        raise ValidationError({"laboratory": "Choose a performing laboratory."})
    team = Team(
        slug=_unique_slug(name),
        name=(name or "").strip(),
        description=(description or "").strip(),
        is_default=bool(is_default),
    )
    if laboratory is not None:
        team.laboratory = laboratory
    _check_laboratory(team)
    # "One default team" holds by moving the default here, in this transaction; the database
    # constraint still guards the result. The other rules are validated as usual.
    team.full_clean(exclude=["is_default"])
    if team.is_default:
        # The team that loses the default changes too: an open form for it is now stale.
        Team.objects.select_for_update().filter(is_default=True).update(
            is_default=False, revision=F("revision") + 1
        )
    team.save()
    record_event(actor=actor, action="team.created", obj=team, after=snapshot(team))
    return team


@transaction.atomic
def update_team(*, actor, team_id, expected_revision, reason, **data):
    if "laboratory" in data:
        # A move changes which tickets each member can read. Take this before the account
        # gates, as switching regional access does. Work already under way finishes first.
        hold_region_policy(exclusive=True)
    actor = _admin(actor)
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    # No key changes here, so not FOR UPDATE: what holds a team only against a member being added
    # (key share: notices being sent, the breach job) does not hold up an edit of its details.
    team = Team.objects.select_for_update(no_key=True).get(pk=team_id)
    if team.revision != expected_revision:
        raise ValidationError("This team changed. Reload and review the current record.")
    before = snapshot(team)
    if team.is_default and data.get("is_default") is False:
        raise ValidationError(
            {"is_default": "Make another team the default instead; one team always is."}
        )
    for name in TEAM_FIELDS:
        if name in data:
            value = data[name]
            setattr(team, name, value.strip() if isinstance(value, str) else value)
    _check_default(team)
    moving = before["laboratory"] != team.laboratory_id
    if team.is_active or moving:
        _check_laboratory(team)
    # This invariant includes every ticket, even one outside the administrator's scope.
    # Never change a ticket's laboratory or strand work as a side effect of a setup edit.
    if moving and team.requests.exclude(status="closed").exists():
        raise ValidationError(
            {"laboratory": "Move or finish all remaining tickets before changing laboratories."}
        )
    team.full_clean(exclude=["is_default"])  # the default moves below, as in create_team
    if snapshot(team) == before:
        raise ValidationError("Change at least one detail before saving.")
    if team.is_default and not before["is_default"]:
        Team.objects.select_for_update().filter(is_default=True).exclude(pk=team.pk).update(
            is_default=False, revision=F("revision") + 1
        )
    team.revision += 1
    team.save()
    record_event(
        actor=actor,
        action="team.updated",
        obj=team,
        before=before,
        after=snapshot(team),
        reason=reason,
    )
    if moving:
        from documents.reading import ask_moved_team

        ask_moved_team(actor, team)
    return team


def _staff_member(user):
    """`user` read again and held until the transaction ends, as an assignment of a ticket holds
    its assignee (desk.services._held_assignee), and in the same order, before the team: the
    account FOR NO KEY UPDATE, so a deactivation waits, and its role memberships FOR KEY SHARE, so
    removing one waits; then decided from that reading. Returns the account as read."""
    from accounts.models import User
    from accounts.roles import held_roles

    current = User.objects.select_for_update(no_key=True).filter(pk=user.pk).first()
    roles = held_roles(current, mode="key share") if current is not None else set()
    if (
        current is None
        or current.client_id is not None
        or not current.is_active
        or not roles.intersection(ROLES)
    ):
        raise ValidationError({"user": "Choose an active staff account."})
    return current


@transaction.atomic
def add_member(*, actor, team, user, is_lead=False):
    # The acting account first, as every change holds it (accounts.acting): ending their access
    # waits for this membership and the reading requests it writes, and they are decided from
    # the account as held.
    current = hold_actor(actor)
    if current is None or not can_manage_members(current):
        raise PermissionDenied("Admins and supervisors manage team members.")
    actor = current
    # The person before the team, as a ticket's assignment takes them (desk.services).
    user = _staff_member(user)
    team = Team.objects.select_for_update().get(pk=team.pk)
    if TeamMembership.objects.filter(team=team, user=user).exists():
        raise ValidationError({"user": "This person already belongs to the team."})
    membership = TeamMembership.objects.create(team=team, user=user, is_lead=bool(is_lead))
    record_event(
        actor=actor,
        action="team.member_added",
        obj=team,
        after={"user_id": user.pk, "is_lead": membership.is_lead},
    )
    # A document assigned to the team for reading asks its new member too, in this transaction.
    from documents.reading import ask_team_member

    ask_team_member(actor, team, user)
    return membership


@transaction.atomic
def remove_member(*, actor, membership, reason=""):
    """Remove a member. Their requests in this team that are not closed return to the team's
    queue in the same transaction; returns how many. The membership is locked before those
    requests, the order an assignment takes them in (desk.services._hold_assignment), so an
    assignment to this person in this team either comes first and its ticket is returned here,
    or waits and is refused."""
    from accounts.acting import close_access
    from desk.services import release_assignments

    if not can_manage_members(actor):
        raise PermissionDenied("Admins and supervisors manage team members.")
    # The member's access gate first (accounts.acting): the removal waits for the member's
    # changes under way, and a change of theirs that starts meanwhile waits for the removal.
    # A membership never moves to another person, so its person is read without a lock.
    close_access(TeamMembership.objects.filter(pk=membership.pk).values_list("user_id", flat=True))
    membership = TeamMembership.objects.select_for_update().get(pk=membership.pk)
    team, user = membership.team, membership.user
    membership.delete()
    released = release_assignments(
        actor=actor, user=user, team=team, reason=f"Removed from the team {team.name}"
    )
    record_event(
        actor=actor,
        action="team.member_removed",
        obj=team,
        before={"user_id": user.pk, "is_lead": membership.is_lead},
        after={"requests_released": released},
        reason=(reason or "").strip(),
    )
    return released


@transaction.atomic
def set_lead(*, actor, membership, is_lead):
    if not can_manage_members(actor):
        raise PermissionDenied("Admins and supervisors manage team members.")
    membership = TeamMembership.objects.select_for_update().get(pk=membership.pk)
    if membership.is_lead == bool(is_lead):
        raise ValidationError("Nothing to change.")
    membership.is_lead = bool(is_lead)
    membership.save(update_fields=["is_lead"])
    record_event(
        actor=actor,
        action="team.lead_changed",
        obj=membership.team,
        after={"user_id": membership.user_id, "is_lead": membership.is_lead},
    )
    return membership
