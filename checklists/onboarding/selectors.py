"""Onboarding follows both client directory scope and the current checklist assignment."""

from django.db.models import Exists, OuterRef, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404

from accounts.roles import ROLES, effective_roles
from clients.models import Client
from clients.permissions import MANAGE_ROLES
from desk.permissions import SUPERVISOR_ROLES
from region_access.clients import client_readers, locked_client, staff_clients

from .. import selectors as checklists
from .models import OnboardingRun, OnboardingStep


def client_managers(actor):
    """Check the switch and management role. Callers also apply organization scope."""
    return checklists.people().filter(
        checklists._enabled(),
        pk=getattr(actor, "pk", None),
        groups__name__in=("admin", *MANAGE_ROLES),
    )


def _clients(actor, *, roles=None):
    if getattr(actor, "pk", None) is None:
        return Client.objects.none()
    if roles is None:
        roles = effective_roles(actor)
    if not roles.intersection(ROLES):
        return Client.objects.none()
    readers = checklists.people().filter(pk=actor.pk)
    if roles.intersection(SUPERVISOR_ROLES):
        # A lazy directory query built with wider ticket access must still qualify at use.
        readers = readers.filter(groups__name__in=("admin", *SUPERVISOR_ROLES))
    return staff_clients(actor, roles=roles).filter(checklists._enabled(), Exists(readers))


def client_for(actor, pk):
    return get_object_or_404(_clients(actor), pk=pk)


def can_manage(actor, client):
    return bool(
        getattr(actor, "pk", None)
        and _clients(actor).filter(Exists(client_managers(actor)), pk=client.pk).exists()
    )


def runs(actor, *, roles=None):
    if getattr(actor, "pk", None) is None:
        return OnboardingRun.objects.none()
    assigned = OnboardingStep.objects.filter(run_id=OuterRef("pk"), assignee_id=actor.pk)
    return OnboardingRun.objects.filter(
        Exists(client_managers(actor)) | Exists(assigned), client__in=_clients(actor, roles=roles)
    )


def steps(actor, *, roles=None):
    return OnboardingStep.objects.filter(run__in=runs(actor, roles=roles))


def people(actor, client):
    """Use the stored country even when the caller holds an earlier client object."""
    if getattr(actor, "pk", None) is None or not client.pk:
        return checklists.people().none()
    country = Client.objects.filter(pk=client.pk).values("country")
    return checklists.people().filter(
        Exists(client_managers(actor)),
        Exists(_clients(actor).filter(pk=client.pk)),
        client_readers(client.pk, Subquery(country)),
    )


def hold_client(actor, pk):
    """Keep the directory and regional placement stable through a change or export."""
    try:
        return locked_client(actor, pk)
    except Client.DoesNotExist:
        raise Http404 from None


def locked_run(actor, pk):
    # A reassignment can remove the reader while we wait on the run. Check again
    # in a fresh statement after acquiring both the aggregate and directory locks.
    run = get_object_or_404(runs(actor).select_for_update(), pk=pk)
    run.client = hold_client(actor, run.client_id)
    if not runs(actor).filter(pk=pk).exists():
        raise Http404
    return run
