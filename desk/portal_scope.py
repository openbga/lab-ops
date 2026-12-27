"""Reads of requests for client portal accounts (docs/architecture.md "Authorization").

`portal_requests` finds the tickets an active portal account can read. `portal_audience`
finds the active portal accounts that can read one ticket. Both stay within the account's
organization and apply the same visibility rules:

- whole organization: every request of the organization;
- listed sites: the requests for those sites;
- the requests the account raised itself through the portal (raised_by);
- never: a privacy ticket, even for the account that raised it;
- never: a request in a restricted category that the account did not raise.

Without an effective grant, only the raiser's access remains. Inactive accounts and staff
have no portal access. A request outside the result answers 404.
"""

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q

from accounts.grant_ends import in_force
from accounts.models import User
from clients.models import ClientSite, PortalAccess
from clients.portal import client_scope, current_access
from taxonomy.models import RequestCategory

from .models import Channel, ServiceRequest


def raised_by(user):
    """Requests the account raised itself through the portal. Only these count as "its own":
    a request it logged in another capacity (staff intake by phone) never does, even if the
    account could change kind (it cannot: clients.signals and the account trigger)."""
    return Q(created_by=user, channel=Channel.PORTAL)


def portal_categories(*, own=False):
    """Categories readable through a portal grant, or on a ticket the reader raised.

    Shared by ticket reads and the inverse lookup of eligible client approvers.
    """
    categories = RequestCategory.objects.exclude(preset="privacy")
    return categories if own else categories.filter(is_restricted=False)


def _visible_to(user, grant):
    """A grant can add ordinary tickets. Only a portal raiser can see a restricted one."""
    own = raised_by(user) & Q(category__in=portal_categories(own=True))
    if grant is None:
        return own
    return own | (Q(category__in=portal_categories()) & grant)


def portal_requests(user):
    """Requests this portal account may read. Out-of-scope requests answer 404."""
    if not user.is_authenticated or user.client_id is None or not user.is_active:
        return ServiceRequest.objects.none()
    requests = client_scope(ServiceRequest.objects.all(), user)
    access = current_access(user)
    grant = None
    if access is not None:
        grant = Q() if access.whole_organization else Q(site__in=access.sites.values("pk"))
    return requests.filter(_visible_to(user, grant))


def portal_audience(ticket, *, linked_only=False):
    """Readers of an already scoped ticket. For notices only the raiser and accounts
    linked to the ticket's contact qualify. Read the ticket and grants in one statement
    so an earlier copy of its site, category or contact cannot widen the audience."""
    if ticket.client_id is None:
        return User.objects.none()
    # The grant is inside the ticket query, which in turn is inside the account query.
    grants = PortalAccess.objects.filter(
        in_force(),
        Q(whole_organization=True) | Q(sites=OuterRef("site_id")),
        user_id=OuterRef(OuterRef("pk")),
        client_id=ticket.client_id,
    )
    if linked_only:
        grants = grants.filter(contact_id=OuterRef("contact_id"))
    visible = ServiceRequest.objects.filter(
        _visible_to(OuterRef("pk"), Exists(grants)), pk=ticket.pk, client_id=ticket.client_id
    )
    return User.objects.filter(Exists(visible), is_active=True, client_id=ticket.client_id)


def portal_sites(user):
    """Active sites this account may raise a request for: the organization's with a
    whole-organization grant, its listed sites otherwise, and none without a grant (it raises
    for its organization, with no site)."""
    sites = client_scope(ClientSite.objects.filter(is_active=True), user)
    access = current_access(user)
    if access is None:
        return sites.none()
    if not access.whole_organization:
        sites = sites.filter(pk__in=access.sites.values("pk"))
    return sites.order_by("name", "pk")


def site_required(user, site_count=None):
    """Whether a raise form must ask for a site: the account is narrowed to sites, or it sees
    the whole organization and that has more than one active site. Never without a grant.
    `site_count`: the number of portal_sites(user) the caller already read, so that the answer and
    the sites it offers come from the same reading."""
    access = current_access(user)
    if access is None:
        return False
    if not access.whole_organization:
        return True
    if site_count is not None:
        return site_count > 1
    organization_sites = client_scope(ClientSite.objects.filter(is_active=True), user)
    return organization_sites.count() > 1


def check_portal_site(user, site):
    """Refuse a site the portal account may not raise a request for, and a missing site where
    one is required."""
    if site is None:
        if site_required(user):
            raise ValidationError({"site": "Choose the site this ticket is about."})
        return
    if not portal_sites(user).filter(pk=site.pk).exists():
        if current_access(user) is None:
            raise ValidationError(
                {"site": "Your account is not linked to any site yet; raise it without a site."}
            )
        raise ValidationError({"site": "Choose one of your sites."})
