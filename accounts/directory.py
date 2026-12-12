"""Portal identities follow the directory. Staff identity administration stays lab-wide."""

from django.db.models import Exists, OuterRef, Q

from clients.models import Client
from region_access.clients import locked_client, staff_clients
from region_access.models import region_access_enabled
from region_access.scope import policy_off, unrestricted_regions

from .models import User
from .roles import ROLES, effective_roles


def organizations(viewer):
    """A superuser need not have a laboratory role. Such an owner still manages
    every account while limits are off, and staff only when they are on."""
    if viewer is not None and (roles := effective_roles(viewer)).intersection(ROLES):
        return staff_clients(viewer, roles=roles)
    return Client.objects.filter(policy_off())


def accounts(viewer):
    """Callers first check their own right to review or manage accounts."""
    if viewer is None:
        return User.objects.filter(policy_off())
    return User.objects.filter(Q(client__isnull=True) | Q(client__in=organizations(viewer)))


def human_accounts(queryset):
    """Keep automated accounts out of selections for human work."""
    from jobs.models import JobSettings

    automated = JobSettings.objects.filter(
        Q(system_account_id=OuterRef("pk")) | Q(rule_account_id=OuterRef("pk"))
    )
    return queryset.filter(~Exists(automated), is_machine=False)


def is_unrestricted_admin(user):
    """An active human administrator with access to every region."""
    return (
        user is not None
        and user.is_authenticated
        and human_accounts(
            User.objects.filter(
                unrestricted_regions(user),
                pk=user.pk,
                is_active=True,
                client=None,
                groups__name="admin",
            )
        ).exists()
    )


def can_read_snapshot(viewer, organization_id):
    """An old portal snapshot with no organization id needs access to every region."""
    if organization_id is not None:
        return organizations(viewer).filter(pk=organization_id).exists()
    if viewer is not None and effective_roles(viewer).intersection(ROLES):
        return User.objects.filter(unrestricted_regions(viewer), pk=viewer.pk).exists()
    return not region_access_enabled()


def hold_organizations(owner, *organization_ids):
    """After the account gates, lock the original and proposed organizations and
    recheck both after the last wait. A move also holds the directory lock."""
    ids = set(organization_ids) - {None}
    if not ids or not region_access_enabled():
        return
    if not effective_roles(owner).intersection(ROLES):
        raise User.DoesNotExist
    try:
        for pk in sorted(ids):
            locked_client(owner, pk)
    except Client.DoesNotExist:
        raise User.DoesNotExist from None
    if organizations(owner).filter(pk__in=ids).count() != len(ids):
        raise User.DoesNotExist
