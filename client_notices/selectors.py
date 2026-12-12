"""Read scopes for staff, individual portal accounts and the outbox."""

from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import PermissionDenied
from django.db import OperationalError, transaction
from django.db.models import Case, Exists, F, OuterRef, Q, Value, When
from django.utils import timezone

from accounts.directory import human_accounts
from accounts.grant_ends import in_force
from accounts.models import User
from clients.models import Client, ClientSite, PortalAccess
from jobs.locks import is_lock_unavailable, share_lock
from region_access.scope import unrestricted_regions

from .models import Notice, Recipient


def today(now=None):
    return timezone.localdate(now, timezone.get_default_timezone())


def _managers(actor):
    if not getattr(actor, "is_authenticated", False):
        return User.objects.none()
    return human_accounts(
        User.objects.filter(
            unrestricted_regions(actor),
            pk=actor.pk,
            client_id=None,
            is_active=True,
            groups__name__in=("admin", "supervisor"),
        )
    )


def can_manage(actor):
    return _managers(actor).exists()


def require_manager(actor):
    if not can_manage(actor):
        raise PermissionDenied(
            "Only administrators and supervisors with access to all regions can manage "
            "client notices."
        )


def client_target_label(client):
    return f"{client.name} ({client.account_number})" if client.account_number else client.name


def site_target_label(site):
    name = f"{site.name} ({site.code})" if site.code else site.name
    return f"{name} · {client_target_label(site.client)}"


def staff_notices(actor):
    return Notice.objects.filter(Exists(_managers(actor))).select_related("withdrawal", "posted_by")


def with_status(queryset, *, now=None):
    day = today(now)
    return queryset.annotate(
        state=Case(
            When(withdrawal__isnull=False, then=Value("Withdrawn")),
            When(starts_on__gt=day, then=Value("Scheduled")),
            When(ends_on__lt=day, then=Value("Expired")),
            default=Value("Active"),
        )
    )


def eligible_recipients(*, now=None):
    """The frozen audience narrowed by the current account, organization and site grants.

    An account whose scope changed needs at least one *originally matched* active site.
    A whole-organization notice needs only a current account in that organization.
    """
    day = today(now)
    sites = ClientSite.objects.filter(is_active=True, client_id=OuterRef("client_id"))
    granted = sites.filter(portal_accesses__user_id=OuterRef("user_id"))
    valid = in_force("user__portal_access__ends_at")
    if now is not None:
        valid = Q(user__portal_access__ends_at=None) | Q(user__portal_access__ends_at__gt=now)
    site_scope = (
        Q(user__portal_access__client_id=F("client_id"))
        & valid
        & (
            Q(
                user__portal_access__whole_organization=True,
                site_ids__overlap=ArraySubquery(sites.order_by().values("pk")),
            )
            | Q(site_ids__overlap=ArraySubquery(granted.order_by().values("pk")))
        )
    )
    return Recipient.objects.filter(
        Q(notice__ends_on=None) | Q(notice__ends_on__gte=day),
        Q(site_ids=[]) | site_scope,
        notice__starts_on__lte=day,
        notice__withdrawal__isnull=True,
        user__client_id=F("client_id"),
        user__in=human_accounts(User.objects.filter(is_active=True)),
        client__is_active=True,
    )


def portal_recipients(actor, *, now=None):
    if not getattr(actor, "is_authenticated", False) or actor.client_id is None:
        return Recipient.objects.none()
    return (
        eligible_recipients(now=now)
        .filter(user_id=actor.pk, client_id=actor.client_id)
        .select_related("notice", "acknowledgement")
        .order_by("-notice__posted_at", "-notice_id")
    )


def is_eligible(recipient, *, now=None):
    return eligible_recipients(now=now).filter(pk=recipient.pk).exists()


def hold_audience(user_ids, client_ids, site_ids, *, nowait=False):
    """After the account gates, hold the rows on which eligibility depends.

    The same lock order applies to posting, acknowledging and delivery. Access changes
    through the portal grant service take the account gate even for an initial grant.
    """
    share_lock(User, user_ids, nowait=nowait)
    share_lock(Client, client_ids, nowait=nowait)
    if site_ids:
        grants = PortalAccess.objects.filter(user_id__in=user_ids)
        share_lock(PortalAccess, grants.values_list("pk", flat=True), nowait=nowait)
        through = PortalAccess.sites.through
        links = through.objects.filter(portalaccess__in=grants, clientsite_id__in=site_ids)
        share_lock(through, links.values_list("pk", flat=True), nowait=nowait)
        share_lock(ClientSite, site_ids, nowait=nowait)


def hold_recipient(recipient, *, nowait=False):
    """After the account gate and notice lock, hold eligibility rows until commit.

    Recheck eligibility *after* taking the locks. A delivery worker that cannot wait can
    leave a busy recipient for the next pass without losing its outer transaction.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Hold a recipient in the transaction that checks it.")
    try:
        with transaction.atomic():
            hold_audience(
                [recipient.user_id], [recipient.client_id], recipient.site_ids, nowait=nowait
            )
    except OperationalError as exc:
        if nowait and is_lock_unavailable(exc):
            return False
        raise
    return True
