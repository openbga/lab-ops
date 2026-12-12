"""Staff directory scope. A ticket and a current address are independent reasons for access."""

from django.db.models import Exists, OuterRef, Q

from clients.models import Client, ClientSite
from desk.selectors import reads_client_ticket, staff_requests
from locations.models import RegionCountry, hold_locations

from .models import RegionGrant, region_access_enabled
from .scope import policy_off, region_grants, unrestricted_regions


def countries_for(user):
    """Countries currently placed in a named region held by the account."""
    return RegionCountry.objects.filter(
        region__is_active=True, region_id__in=region_grants(user).values("region_id")
    ).values("country")


def _in_countries(countries):
    sites = ClientSite.objects.filter(
        client_id=OuterRef("pk"), is_active=True, country__in=countries
    )
    return Q(country__in=countries) | Exists(sites)


def staff_clients(user, roles=None):
    """Read the grants, locations and authorized tickets in the directory statement."""
    tickets = staff_requests(user, roles=roles).filter(client_id=OuterRef("pk"))
    return Client.objects.filter(
        unrestricted_regions(user) | _in_countries(countries_for(user)) | Exists(tickets)
    )


def without_region(queryset, user):
    """The correction list is for holders of Every region, even for ticket readers."""
    countries = RegionCountry.objects.filter(region__is_active=True).values("country")
    return queryset.filter(~policy_off(), Exists(region_grants(user).filter(region=None))).exclude(
        _in_countries(countries)
    )


def client_readers(client_id, country):
    """A condition on staff accounts for an appointment, using the proposed country.

    Before creation there are no sites or tickets. Every region also covers organizations
    with no country, or countries outside the current map.
    """
    covered = Q(country=country)
    if client_id is not None:
        sites = ClientSite.objects.filter(client_id=client_id, is_active=True)
        covered |= Q(country__in=sites.values("country"))
    regions = RegionCountry.objects.filter(covered, region__is_active=True)
    grants = RegionGrant.objects.in_force().filter(
        Q(region_id=None) | Q(region_id__in=regions.values("region_id"))
    )
    readers = policy_off() | Q(pk__in=grants.values("user_id"))
    if client_id is not None:
        readers |= reads_client_ticket(client_id)
    return readers


def require_client(user, client_id):
    """Check again after a lock wait, including any ticket the account relies on."""
    if not staff_clients(user).filter(pk=client_id).exists():
        raise Client.DoesNotExist("No such organization.")


def locked_client(user, client_id):
    """Lock the organization and check access in a fresh statement after any wait.

    A change of the organization's country or of an active site's country locks the same
    organization. Changes to the country map wait for hold_locations. Callers hold the
    acting account, and recheck after any further locks they take.
    """
    if region_access_enabled():
        hold_locations()
    client = staff_clients(user).select_for_update().get(pk=client_id)
    require_client(user, client_id)
    return client
