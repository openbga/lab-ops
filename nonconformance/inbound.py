"""Quality operations for a connected system, inside its authorized request transaction.

The transport holds the system policy and module switch. No machine acquires a staff role.
"""

import re

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.utils import timezone

from core import history
from inbound.models import Scope
from links.services import quality_reference

from . import capa_selectors, services
from .models import ExternalLink, ExternalOrigin, LinkRole, Nonconformance


def _attach(call, nc, reference, scope):
    link, _ = quality_reference(call.actor, system=call.system, **reference)
    call.require(scope)
    return services._attach_record(call.actor, nc, link, LinkRole.INVOLVED)


@history.change
def open_record(call, *, title, description, source, severity, area, raised_by, reference):
    call.require(Scope.NC_OPEN)
    if call.replay:
        # The original reference may have been removed. The origin is permanent.
        ExternalOrigin.objects.get(
            nonconformance_id=call.replay.activity.nc_ids[0],
            nonconformance__raised_by=call.actor,
            reference__link__system=call.system,
        )
        return None

    services._hold_watches()
    details = services._details(title, description, source, severity, area)
    name = services._text(raised_by, "raised_by", "The external raiser", 120)
    nc = services._create(call.actor, owner=None, **details)
    origin = _attach(call, nc, reference, Scope.NC_OPEN)
    ExternalOrigin.objects.create(nonconformance=nc, reference=origin, raised_by_name=name)
    return nc


def _locked_record(call, number, scope):
    """All changes to active links lock the record. Check membership again after any wait."""
    call.require(scope)
    if not re.fullmatch(r"NC-[0-9]{6,17}", number):
        raise Http404
    references = ExternalLink.objects.filter(
        nonconformance=OuterRef("pk"),
        removed_at__isnull=True,
        link__system=call.system,
        link__is_person=False,
    )
    origins = ExternalOrigin.objects.filter(
        nonconformance=OuterRef("pk"), reference__link__system=call.system
    )
    allowed = Nonconformance.objects.filter(number=number).filter(
        Q(raised_by=call.actor) & Exists(origins) | Exists(references)
    )
    if scope == Scope.NC_READ:
        allowed = allowed.only("number", "status", "impact", "effectiveness", "closed_at")
    nc = allowed.select_for_update().get()
    if not allowed.filter(pk=nc.pk).exists():
        raise Http404
    call.require(scope)
    return nc


def read_record(call, number):
    nc = _locked_record(call, number, Scope.NC_READ)
    closed = (
        timezone.localdate(nc.closed_at, timezone.get_default_timezone()) if nc.closed_at else None
    )
    return nc, {
        "impact": nc.impact or None,
        "effectiveness": nc.effectiveness or None,
        "closed_on": closed.isoformat() if closed else None,
        "capas": [
            {"number": number, "status": status}
            for number, status in capa_selectors.capas_of(nc).values_list(
                "capa__number", "capa__status"
            )
        ],
    }


@history.change(
    automatic_reason="The connected system identified another involved record.",
    propagate_reason=True,
)
def link_record(call, number, reference):
    nc = _locked_record(call, number, Scope.NC_LINK)
    if call.replay:
        return None
    if nc.is_closed:
        raise ValidationError(services.CLOSED)
    history.track("nc", nc)
    _attach(call, nc, reference, Scope.NC_LINK)
    return nc
