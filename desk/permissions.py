"""Who works requests. Views and services both check these (docs/product.md "Roles and
capabilities")."""

from accounts.roles import has_role

# Every staff role reads and works non-restricted requests. Supervisors (and admin, which implies
# it) also read restricted ones, unmark complaints, withdraw replies and review complaints.
SUPERVISOR_ROLES = ("supervisor",)


def is_supervisor(user):
    return has_role(user, *SUPERVISOR_ROLES)


def may_transfer(user, request):
    """A supervisor or a lead of the team handing over the ticket."""
    return is_supervisor(user) or request.team.memberships.filter(user=user, is_lead=True).exists()
