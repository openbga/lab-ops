"""Region and performing laboratory limits on staff access.

The switch, memberships and grants are part of the statement that reads the record. A queryset
built before an access change, or checked again after a lock wait, uses the current scope.
Callers check roles and any narrower permissions (desk.selectors for ticket reads).
"""

from django.db.models import Exists, Q

from teams.models import TeamMembership

from .models import RegionGrant, RegionPolicy


def policy_off():
    return Q(~Exists(RegionPolicy.objects.filter(pk=1, is_enabled=True)))


def region_grants(user):
    """Regions held at the start of this transaction, including NULL for every region."""
    return RegionGrant.objects.in_force().filter(user_id=user.pk)


def unrestricted_regions(user):
    """A condition on any row. Every region also covers records with no region."""
    return policy_off() | Exists(region_grants(user).filter(region_id=None))


def ticket_scope(user):
    """A condition on ServiceRequest, using the places stored on the ticket. Membership of
    any team at its performing laboratory counts, regardless of the regions the lab serves.
    Subqueries keep counts and pagination independent of the number of grants or teams."""
    return ticket_scope_for_id(user.pk)


def ticket_scope_for_id(user_id):
    """Also accepts a reference to an outer staff account, for grouped owner choices."""
    memberships = TeamMembership.objects.filter(user_id=user_id)
    grants = RegionGrant.objects.in_force().filter(user_id=user_id)
    return (
        policy_off()
        | Exists(grants.filter(region_id=None))
        | Q(region_id__in=grants.values("region_id"))
        | Q(laboratory_id__in=memberships.values("team__laboratory_id"))
    )


def _recipients(region_id, laboratory_id):
    grants = RegionGrant.objects.in_force().filter(Q(region_id=None) | Q(region_id=region_id))
    members = TeamMembership.objects.filter(team__laboratory_id=laboratory_id)
    return policy_off() | Q(pk__in=grants.values("user_id")) | Q(pk__in=members.values("user_id"))


def ticket_recipients(ticket):
    """The converse of ticket_scope, for a queryset of possible staff recipients."""
    return _recipients(ticket.region_id, ticket.laboratory_id)


def may_read_location(user, region_id, laboratory_id):
    """Test one staff account against a placement the caller holds."""
    from accounts.models import User

    return User.objects.filter(_recipients(region_id, laboratory_id), pk=user.pk).exists()
