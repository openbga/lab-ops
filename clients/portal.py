"""The client portal: the pages a client portal account sees.

Every query starts from the signed-in account's own client organization (`user.client_id`); a
record of another organization is indistinguishable from a missing one (404). Staff accounts are
refused (403). Feature apps add portal pages with `client_required` and the same scoping.
"""

from datetime import timedelta
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from accounts.grant_ends import database_today, last_day_of
from core.concurrency import one_reading, reading_account
from core.lab_profile import display_logo
from core.modules import enabled_for
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

from .models import ClientContact, PortalAccess


def client_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.user.client_id is None or not request.user.is_active:
            raise PermissionDenied("The client portal is for client accounts.")
        return view(request, *args, **kwargs)

    return wrapper


def client_scope(queryset, user, field="client_id"):
    """`queryset` narrowed to the account's own organization; never broadened."""
    return queryset.filter(**{field: user.client_id})


def current_access(user):
    """The account's effective portal grant, or None.

    None for an account that is not an active portal account, has no access record, holds
    access granted for another organization (it was moved: PortalAccess.applies_to), holds an
    access that has ended (its end, PortalAccess.ends_at, has passed by the database's clock at the
    start of the transaction: accounts.grant_ends), or holds an access that grants nothing
    (neither the whole organization nor any site, as after a reset). Every portal read that
    depends on scope (desk.portal_scope, portal_contacts) uses this, so "no grant" means the same
    everywhere: the account's own portal requests, no site choice, and only the contacts who
    serve the whole organization.
    """
    from accounts.grant_ends import in_force

    if not user.is_authenticated or user.client_id is None or not user.is_active:
        return None
    access = (
        PortalAccess.objects.filter(user=user, client_id=user.client_id).filter(in_force()).first()
    )
    if access is None or not access.applies_to(user):
        return None
    if not access.whole_organization and not access.sites.exists():
        return None
    return access


def portal_contacts(user):
    """Active contacts of the account's organization that it may see (requirement C4, decision of
    2026-11-17): all of them with a whole-organization grant; otherwise the contacts who serve the
    whole organization (no sites listed) and, with listed sites, those who serve one of them."""
    contacts = client_scope(ClientContact.objects.filter(is_active=True), user)
    access = current_access(user)
    if access is not None and access.whole_organization:
        return contacts
    serves = Q(sites__isnull=True)
    if access is not None:
        serves |= Q(sites__in=access.sites.values("pk"))
    return contacts.filter(serves).distinct()


def _access_ending(user):
    grant = current_access(user)
    if grant is None or grant.ends_at is None:
        return None
    last_day = last_day_of(grant.ends_at)
    today = database_today()
    return last_day if today <= last_day <= today + timedelta(days=30) else None


@never_cache
@transaction.non_atomic_requests
@client_required
def home(request):
    from client_notices.portal import pending_acknowledgements
    from client_notices.selectors import portal_recipients
    from desk.portal_dashboard import home_queues
    from documents.client_instructions import portal_reader

    with one_reading():
        reader = reading_account(request)
        if reader.client_id is None or not reader.is_active:
            raise PermissionDenied("The client portal is for client accounts.")
        counted_at = timezone.now()
        client = reader.client
        laboratory = PerformingLaboratory.objects.filter(pk=INITIAL_LABORATORY_ID).first()
        queues = home_queues(reader)
        notices = portal_recipients(reader)
        sections = [
            (item.queue.anchor, item.queue.title)
            for key, item in queues.items()
            if key not in ("waiting", "decisions") or item.count != 0
        ]
        sections.insert(-3, ("portal-notices-heading", "Notices"))
        sections.insert(-2, ("service-menu-heading", "How can we help?"))
        sections.append(("portal-organization-heading", "Your organization"))
        return render(
            request,
            "clients/portal/home.html",
            {
                "show_instructions": enabled_for(request, "documents") and portal_reader(reader),
                "queues": queues,
                "latest_notices": notices[:5],
                "pending_notice_count": pending_acknowledgements(notices),
                "open_count": queues["open"].count,
                "waiting_count": queues["waiting"].count,
                "page_title": client.name,
                "counted_at": counted_at,
                "client": client,
                "contacts": portal_contacts(reader).order_by("name", "pk"),
                "laboratory": laboratory,
                "logo": display_logo(laboratory),
                "access_last_day": _access_ending(reader),
                "portal_sections": sections,
            },
        )
