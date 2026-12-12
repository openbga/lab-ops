"""Reads of requests for staff. Every staff list, page, search, count, dashboard queue, timeline
and partial starts from staff_requests(user); a request outside it answers 404. A ticket's own page
and what it shows start from openable_requests(user), which adds current assignments and
restricted tickets opened with emergency access (desk.emergency)."""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, F, OuterRef, Q

from accounts.roles import ROLES, direct_grants, effective_roles
from region_access.models import RegionPolicy
from region_access.scope import policy_off, ticket_scope, ticket_scope_for_id
from teams import access as team_access
from teams.models import TeamMembership, TeamPolicy

from .models import ServiceRequest
from .permissions import SUPERVISOR_ROLES


def ticket_limits_enabled():
    """Whether administrative totals and history must follow the reader’s ticket scope."""
    regions = RegionPolicy.objects.filter(is_enabled=True).values("pk")
    teams = TeamPolicy.objects.filter(is_enabled=True).values("pk")
    return regions.union(teams).exists()


def ticket_limits_off():
    """A condition on any row for readers of laboratory-wide ticket totals and history."""
    return policy_off() & team_access.policy_off()


def contact_ticket(*, ticket_id, contact_id, site_id):
    """One mailbox thread, tied to its recorded contact and original site.

    A service checks mailbox authorization before using this selector and checks
    the current contact, category and site again under locks before writing or sending.
    A contact is never an application user and has no staff or portal scope.
    """
    if not contact_id or not ticket_id:
        return ServiceRequest.objects.none()
    return ServiceRequest.objects.filter(
        pk=ticket_id,
        contact_id=contact_id,
        contact__client_id=F("client_id"),
        client__is_active=True,
        contact__is_active=True,
        site_id=site_id,
    )


def staff_requests(user, roles=None):
    """Requests this staff account may read. Raises PermissionDenied for anyone else.

    Location limits apply to all roles. Supervisors and holders of the all-teams grant
    can read across teams even when team access is enabled. A restricted
    category also needs membership of the request's team or the supervisor role.

    `roles`, when given, are the account's roles as the caller read and holds them
    (accounts.roles.held_roles), and the decision takes them from that reading; otherwise they
    are read now.
    """
    return _staff_scope(user, roles)


def assigned_requests(user):
    """Normal ticket scope plus the work that an active account currently holds.

    Decision and task services must also check the specific assignment. This queryset
    is never the basis of a general mutation, organization lookup or staff queue.
    """
    return _staff_scope(user, None, assignments=True)


def openable_requests(user, roles=None, *, assignments=True):
    """The requests this staff account may open on their own pages: staff_requests,
    temporary assignments on unrestricted tickets and restricted tickets opened with emergency
    access while that use is in force. Raises PermissionDenied for anyone else.

    Only a ticket's own page and what it shows read through this: the page, its files, its form
    details, its links and the reveals of its patient information. Every list, search, count,
    timeline, notice and change reads staff_requests, so a ticket opened by emergency access is in
    none of them and no change to it is accepted."""
    from .emergency import opened_ticket_ids

    return _staff_scope(user, roles, opened=opened_ticket_ids(user), assignments=assignments)


def emergency_requests(user):
    """Candidates for the restricted ticket opening form only. An eligible reader can set
    aside the category restriction on one ticket, never its location or team limits."""
    from .emergency import is_eligible

    if not is_eligible(user):
        return ServiceRequest.objects.none()
    return _staff_scope(user, None, emergency=True).exclude(category__preset="privacy")


def review_requests(user, roles=None):
    """For the audit workspace and its notices after checking reviewer access. With both access
    policies off, only privacy tickets still require ordinary access."""
    return _staff_scope(user, roles, review=True)


def patient_grant(user_id):
    """Apply the additional grant in the ticket query, including when checking another
    account's reach through a ticket. A switch-off keeps existing desk tickets protected."""
    from django.contrib.auth.models import Group

    direct = direct_grants(
        user_id=user_id,
        permission__codename="view_patient_information",
        permission__content_type__app_label="accounts",
    )
    through_role = Group.objects.filter(
        user=user_id,
        permissions__codename="view_patient_information",
        permissions__content_type__app_label="accounts",
    )
    return Exists(direct) | Exists(through_role)


def _privacy_scope(user_id):
    return ~Q(category__preset="privacy") | patient_grant(user_id)


def reads_client_ticket(client_id):
    """An Exists condition on User for the choice of an organization's account owner. The
    outer account may reach the client through a ticket only if it can read that ticket."""
    return reads_ticket(client_id=client_id)


def reads_ticket(**filters):
    """On User, ordinary staff scope for at least one matching ticket, in the same query."""
    from accounts.models import User

    account_id = OuterRef(OuterRef("pk"))
    roles = User.groups.through.objects.filter(
        user_id=account_id, user__is_active=True, user__client_id=None, group__name__in=ROLES
    )
    supervisor = Exists(roles.filter(group__name__in=("admin", *SUPERVISOR_ROLES)))
    member = Exists(TeamMembership.objects.filter(team_id=OuterRef("team_id"), user_id=account_id))
    tickets = ServiceRequest.objects.filter(
        Exists(roles),
        ticket_scope_for_id(account_id),
        _privacy_scope(OuterRef(account_id)),
        supervisor
        | member
        | (Q(category__is_restricted=False) & team_access.across_teams(account_id)),
        **filters,
    )
    return Exists(tickets)


def _staff_scope(user, roles, *, opened=None, review=False, assignments=False, emergency=False):
    if roles is None:
        roles = effective_roles(user)
    if not roles.intersection(ROLES):
        raise PermissionDenied("Your role does not permit this action.")
    scope = ticket_scope(user)
    if not roles.intersection(SUPERVISOR_ROLES):
        member = TeamMembership.objects.filter(team=OuterRef("team"), user=user)
        other_teams = team_access.across_teams(user.pk)
        if not emergency:
            readable = Q(category__is_restricted=False)
            if opened is not None:
                readable |= ~Q(category__preset="privacy") & Q(pk__in=opened)
            if review:
                readable |= ~Q(category__preset="privacy") & ticket_limits_off()
            other_teams &= readable
        scope &= Exists(member) | other_teams
    if assignments:
        from approvals import eligibility
        from ticket_tasks import selectors as tasks

        # Existing assignments cross locations with team access off. With it on,
        # they can set aside only the team limit, never the location or category.
        own_work = Q(pk__in=eligibility.assigned(user)) | Q(pk__in=tasks.assigned(user))
        scope |= (
            Q(category__is_restricted=False)
            & own_work
            & (team_access.policy_off() | ticket_scope(user))
        )
    return ServiceRequest.objects.filter(scope, _privacy_scope(user.pk))


def locked_in_scope(scope, request_id):
    """Request `request_id`, locked FOR UPDATE until the transaction ends, if `scope` (a reader's
    staff_requests or portal_requests) holds it both before and after the lock; otherwise
    ServiceRequest.DoesNotExist, which pages answer as 404.

    The row is locked by its id alone and the scope is read again afterwards, in a new statement
    that sees what committed while the lock was awaited. Locking through the scope query would
    not do: a scope joined to other tables (the category, for staff without the supervisor role
    and for portal accounts) is rechecked by PostgreSQL, for a row it waited for, against the
    joined rows it read before waiting, so a ticket a colleague recategorized meanwhile would
    drop out as if it had left the reader's scope. The first reading answers a reader who may not
    open the ticket before any lock is taken.

    `scope` was built from the reader's account before the wait,
    so the caller reads the account again right after this lock (desk.services.settle,
    settle_portal), before deciding anything about the ticket."""
    if not scope.filter(pk=request_id).exists():
        raise ServiceRequest.DoesNotExist("No such ticket.")
    locked = ServiceRequest.objects.select_for_update(of=("self",)).filter(pk=request_id).first()
    if locked is None or not scope.filter(pk=request_id).exists():
        raise ServiceRequest.DoesNotExist("No such ticket.")
    return locked


def portal_audience(request):
    """The active portal accounts that can read `request` (desk.portal_scope decides). Empty when
    a reply would reach nobody."""
    from accounts.models import User

    from .portal_scope import portal_requests

    if request.client_id is None:
        return []
    accounts = User.objects.filter(client_id=request.client_id, is_active=True)
    return [
        account for account in accounts if portal_requests(account).filter(pk=request.pk).exists()
    ]
