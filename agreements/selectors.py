"""Suppliers span every region. Client agreements follow the current directory scope."""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, Q, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404

from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES, effective_roles
from clients.models import Client
from clients.permissions import MANAGE_ROLES
from core.models import LabModule
from core.modules import require_enabled
from desk.permissions import SUPERVISOR_ROLES
from region_access.clients import client_readers, locked_client, staff_clients
from region_access.scope import unrestricted_regions

from .models import Agreement, Supplier

MODULE = "agreements"


def _staff(roles=ROLES):
    enabled = LabModule.objects.filter(key=MODULE, is_enabled=True)
    return (
        human_accounts(
            User.objects.filter(
                Exists(enabled), is_active=True, client=None, groups__name__in=roles
            )
        )
        .distinct()
        .order_by("username")
    )


def staff(actor):
    require_enabled(MODULE)
    person = _staff().filter(pk=getattr(actor, "pk", None)).first()
    if person is None:
        raise PermissionDenied
    return person


def supplier_managers(actor):
    if getattr(actor, "pk", None) is None:
        return User.objects.none()
    return _staff(("admin", *SUPERVISOR_ROLES)).filter(unrestricted_regions(actor), pk=actor.pk)


def can_manage_suppliers(actor):
    return supplier_managers(actor).exists()


def require_manager(actor):
    require_enabled(MODULE)
    manager = supplier_managers(actor).first()
    if manager is None:
        raise PermissionDenied
    return manager


def suppliers(actor):
    return Supplier.objects.filter(Exists(supplier_managers(actor)))


def client_managers(actor):
    """Check the management role. Reads also require access to the organization."""
    return _staff(("admin", *MANAGE_ROLES)).filter(pk=getattr(actor, "pk", None))


def _clients(actor, *, roles=None):
    if getattr(actor, "pk", None) is None:
        return Client.objects.none()
    if roles is None:
        roles = effective_roles(actor)
    if not roles.intersection(ROLES):
        return Client.objects.none()
    # Keep the wider scope of a supervisor's ticket query only while that role holds.
    required = ("admin", *SUPERVISOR_ROLES) if roles.intersection(SUPERVISOR_ROLES) else ROLES
    return staff_clients(actor, roles=roles).filter(Exists(_staff(required).filter(pk=actor.pk)))


def client_for(actor, pk):
    return get_object_or_404(_clients(actor), pk=pk)


def can_manage_client(actor, client):
    return _clients(actor).filter(Exists(client_managers(actor)), pk=client.pk).exists()


def agreements(actor, *, roles=None):
    if getattr(actor, "pk", None) is None:
        return Agreement.objects.none()
    supplier_access = Q(supplier__isnull=False) & Exists(supplier_managers(actor))
    client_access = Q(client__in=_clients(actor, roles=roles)) & (
        Exists(client_managers(actor)) | Q(reviewer_id=actor.pk)
    )
    return Agreement.objects.filter(supplier_access | client_access)


def people(actor, client):
    """Offer human staff with current directory access to this particular client."""
    if not client.pk:
        return User.objects.none()
    country = Client.objects.filter(pk=client.pk).values("country")
    return _staff().filter(
        Exists(client_managers(actor)),
        Exists(_clients(actor).filter(pk=client.pk)),
        client_readers(client.pk, Subquery(country)),
    )


def hold_client(actor, pk):
    try:
        client = locked_client(actor, pk)
    except Client.DoesNotExist:
        raise Http404 from None
    if not _clients(actor).filter(pk=pk).exists():
        raise Http404
    return client


def hold_supplier(actor, pk):
    supplier = get_object_or_404(suppliers(actor).select_for_update(), pk=pk)
    if not can_manage_suppliers(actor):
        raise Http404
    return supplier


def locked_agreement(actor, pk):
    """Take the agreement, then its party, and check visibility after both waits."""
    agreement = get_object_or_404(agreements(actor).select_for_update(), pk=pk)
    if agreement.client_id:
        agreement.client = hold_client(actor, agreement.client_id)
    else:
        agreement.supplier = hold_supplier(actor, agreement.supplier_id)
    if not agreements(actor).filter(pk=pk).exists():
        raise Http404
    return agreement
