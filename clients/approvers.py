"""Client approval authority on a ticket the caller has already scoped."""

from django.core.exceptions import ValidationError
from django.db import OperationalError, connection, transaction
from django.db.models import Exists, OuterRef, Q

from accounts.grant_ends import in_force
from accounts.models import User
from desk.models import Channel
from desk.portal_scope import portal_categories, portal_requests, raised_by
from jobs.locks import is_lock_unavailable, share_lock
from taxonomy.models import RequestCategory

from .models import Client, ClientSite, PortalAccess


def _active_site(client_id, site_id):
    return ClientSite.objects.filter(pk=site_id, client_id=client_id, is_active=True)


def _scope(site_id):
    """The intersection of read and approval scopes, in either lookup direction."""
    scope = Q(whole_organization=True, approve_organization=True)
    if site_id is not None:
        scope |= Q(approval_sites=site_id) & (Q(whole_organization=True) | Q(sites=site_id))
    return scope


def _grants(client_id, site_id):
    return PortalAccess.objects.filter(
        _scope(site_id),
        in_force(),
        client_id=client_id,
        client__is_active=True,
        user__client_id=client_id,
        user__is_active=True,
    )


def eligible_approvers(ticket):
    """Current portal readers explicitly authorized to decide for this ticket.

    The extra visibility of one's own tickets never substitutes for either grant.
    Read the category, sites, organization and grant in the same statement, even
    when the caller has earlier copies of those records.
    """
    if ticket.client_id is None:
        return User.objects.none()

    grants = _grants(ticket.client_id, ticket.site_id)
    accounts = User.objects.filter(pk__in=grants.values("user_id"))
    if ticket.site_id is not None:
        accounts = accounts.filter(Exists(_active_site(ticket.client_id, ticket.site_id)))
    category = Q(Exists(portal_categories().filter(pk=ticket.category_id)))
    if ticket.channel == Channel.PORTAL:
        own = Q(pk=ticket.created_by_id)
        category = (~own & category) | (
            own
            & Q(client__allow_self_approval=True)
            & Exists(portal_categories(own=True).filter(pk=ticket.category_id))
        )
    return accounts.filter(category).order_by("pk")


def can_approve(user, ticket):
    if not user.is_authenticated or not user.is_active or user.client_id != ticket.client_id:
        return False
    return eligible_approvers(ticket).filter(pk=user.pk).exists()


def awaiting_decision(user):
    """Workable portal tickets with a live client step the reader can decide."""
    from approvals.eligibility import WORKABLE, visible_answers
    from approvals.runtime_models import Current, State

    tickets = portal_requests(user)
    if not user.is_authenticated or user.client_id is None or not user.is_active:
        return tickets.none()
    grants = _grants(user.client_id, OuterRef("site_id")).filter(user_id=user.pk)
    amounts = visible_answers(OuterRef("ticket_id"), OuterRef("slot__amount_field_id"))
    waiting = Current.objects.filter(
        Q(slot__amount_field_id=None) | Exists(amounts.filter(superseded_at=None)),
        ticket_id=OuterRef("pk"),
        state=State.WAITING,
        slot__client_approval=True,
    )
    return tickets.filter(
        Q(site_id=None) | Exists(_active_site(user.client_id, OuterRef("site_id"))),
        Q(client__allow_self_approval=True) | ~raised_by(user),
        Exists(grants),
        Exists(waiting),
        status__in=WORKABLE,
    )


def hold_approvers(ticket):
    """After holding the actor and ticket, keep the eligibility reading until commit.

    New grants take the organization's row in set_portal_access. Hold even inactive
    approvers to cover reactivation during an external decision. A grant change
    takes the account before the organization, so refuse contention without waiting
    for the account while holding the organization.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("Approvers must be held inside the ticket transaction.")
    if ticket.client_id is None:
        return []
    grants = PortalAccess.objects.filter(_scope(ticket.site_id), client_id=ticket.client_id)
    try:
        with transaction.atomic():
            share_lock(RequestCategory, [ticket.category_id], nowait=True)
            share_lock(Client, [ticket.client_id], nowait=True)
            share_lock(ClientSite, [ticket.site_id], nowait=True)
            share_lock(User, grants.values_list("user_id", flat=True), nowait=True)
            ids = share_lock(PortalAccess, grants.values_list("pk", flat=True), nowait=True)
            if ticket.site_id is not None:
                for through in (PortalAccess.sites.through, PortalAccess.approval_sites.through):
                    links = through.objects.filter(
                        portalaccess_id__in=ids, clientsite_id=ticket.site_id
                    )
                    share_lock(through, links.values_list("pk", flat=True), nowait=True)
    except OperationalError as exc:
        if not is_lock_unavailable(exc):
            raise
        raise ValidationError("Portal access is changing. Reload and review the ticket.") from exc
    return list(eligible_approvers(ticket))
