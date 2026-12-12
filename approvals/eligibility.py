"""The two directions of approval eligibility. A named account or active team can
receive temporary access only while its own ordinary ticket waits. Restricted tickets
always need normal team or supervisor access and regional scope.
"""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, F, OuterRef, Q

from accounts.models import User
from core.lookups import role_holders
from desk.models import Status
from desk.permissions import SUPERVISOR_ROLES, is_supervisor
from desk.selectors import patient_grant, staff_requests
from region_access.scope import ticket_scope_for_id
from teams import access as team_access
from teams.models import TeamMembership, team_access_enabled

from .runtime_models import HUMAN, Attempt, Current, State

WORKABLE = (Status.OPEN, Status.WAITING_CLIENT, Status.WAITING_THIRD_PARTY)


def assigned(user):
    """Candidate IDs for the desk selector, which applies the category restriction.

    Keep the account, team and raiser checks in SQL so reuse after a lock wait reads
    the current grants. Do not call the desk selector from here.
    """
    teams = TeamMembership.objects.filter(user_id=user.pk, team__is_active=True)
    return (
        Current.objects.filter(
            Exists(role_holders().filter(pk=user.pk)),
            Q(attempt__people_ids__contains=[user.pk])
            | Q(attempt__team_id__in=teams.values("team_id")),
            state=State.WAITING,
            ticket__status__in=WORKABLE,
        )
        .exclude(ticket__client_id=None, ticket__created_by_id=user.pk)
        .values_list("ticket_id", flat=True)
    )


def approvers(attempt):
    """Live audience for the given ticket and its immutable recipient selection.

    A transfer can leave a caller with a cached ticket on an immutable attempt.
    Read the placement and restriction in the same statement as the memberships.
    Delivery also checks that the original wait is still current.
    """
    named = Q(pk__in=attempt.people_ids)
    if attempt.team_id:
        named |= Exists(
            TeamMembership.objects.filter(
                user_id=OuterRef("pk"),
                team_id=attempt.team_id,
                team__is_active=True,
            )
        )

    # The outer query is a staff account. As in desk.selectors.reads_client_ticket,
    # team membership and region grants refer past the ticket to that account.
    account = OuterRef(OuterRef("pk"))
    supervisors = User.groups.through.objects.filter(
        user_id=account, group__name__in=("admin", *SUPERVISOR_ROLES)
    )
    members = TeamMembership.objects.filter(user_id=account, team_id=OuterRef("ticket__team_id"))
    location = ticket_scope_for_id(account)
    restricted = location & (Exists(supervisors) | Exists(members))
    ordinary = Q(ticket__category__is_restricted=False) & (team_access.policy_off() | location)
    tickets = (
        Attempt.objects.filter(pk=attempt.pk)
        .alias(region_id=F("ticket__region_id"), laboratory_id=F("ticket__laboratory_id"))
        .filter(ordinary | restricted)
        .filter(~Q(ticket__category__preset="privacy") | patient_grant(OuterRef(account)))
        .exclude(ticket__client_id=None, ticket__created_by_id=OuterRef("pk"))
    )
    return role_holders().filter(named, Exists(tickets))


def _current(attempt, states):
    return Current.objects.filter(
        attempt=attempt, ticket__status__in=WORKABLE, state__in=states
    ).exists()


def can_decide(user, attempt):
    return _current(attempt, [State.WAITING]) and approvers(attempt).filter(pk=user.pk).exists()


def _ordinary_access(user, attempt):
    try:
        return (
            staff_requests(user).filter(pk=attempt.ticket_id).exists()
            and role_holders().filter(pk=user.pk).exists()
        )
    except PermissionDenied:
        return False


def can_reply(user, attempt):
    """A decision does not authorize a client reply on another team's ticket."""
    return not team_access_enabled() or _ordinary_access(user, attempt)


def can_withdraw(user, attempt):
    return (
        _current(attempt, [State.WAITING])
        and _ordinary_access(user, attempt)
        and (
            is_supervisor(user)
            or Current.objects.filter(attempt=attempt, ticket__assignee=user).exists()
        )
    )


def can_ask_again(user, attempt):
    return (
        _current(attempt, HUMAN)
        and _ordinary_access(user, attempt)
        and (is_supervisor(user) or approvers(attempt).filter(pk=user.pk).exists())
        and not Current.objects.filter(
            ticket_id=attempt.ticket_id,
            slot__position__lt=attempt.slot.position,
            state__in=[State.WAITING, State.DECLINED, State.WITHDRAWN],
        ).exists()
    )
