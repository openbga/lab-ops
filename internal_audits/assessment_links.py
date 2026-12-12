"""Corrective work opened from an external assessment belongs to its own quality record."""

from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.acting import acting_change
from core import history
from core.modules import enabled_for
from locations import quality
from nonconformance import capa_services
from nonconformance import services as nc_services
from nonconformance.models import CapaOrigin, Source

from . import assessment_services, services
from .models import ExternalFindingLink


def answering_links(request, *, nc=None, capa=None):
    """Current links for a staff reader of a nonconformance or CAPA, in the page's reading."""
    if not enabled_for(request, services.MODULE) or not enabled_for(request, services.NC_MODULE):
        return []
    services._current_actor(request.user)
    if (nc is None) == (capa is None):
        raise ValueError("Choose one nonconformance or CAPA.")
    record = nc if nc is not None else capa
    return list(
        record.external_finding_links.filter(removed_at__isnull=True)
        .select_related("finding__assessment")
        .order_by("added_at", "pk")
    )


def _lock(actor, assessment, expected_revision, finding, reason, *, removing=False):
    assessment, actor = assessment_services.lock_assessment(actor, assessment, expected_revision)
    finding = assessment_services.lock_finding(assessment, finding, removing=removing)
    services._lock_nc_module()
    reason = services._text(reason, "reason", "A reason", limit=2000)
    return assessment, actor, finding, reason


def _add(actor, assessment, finding, reason, *, nc=None, capa=None):
    link = ExternalFindingLink.objects.create(
        finding=finding, added_by=actor, nonconformance=nc, capa=capa
    )
    assessment_services._record_change(
        actor,
        assessment,
        assessment_services.LINK_OPENED,
        reason=reason,
        after={**services.link_payload(link), "number": (nc or capa).number},
    )


@acting_change
@history.change(propagate_reason=True)
def open_nonconformance(
    *,
    actor,
    assessment,
    expected_revision,
    finding,
    title,
    description,
    severity,
    area="",
    laboratory=quality.UNCHANGED,
    owner=None,
    reason="",
):
    assessment, actor, finding, reason = _lock(
        actor, assessment, expected_revision, finding, reason
    )
    nc = nc_services.raise_nonconformance(
        actor=actor,
        title=title,
        description=description,
        source=Source.EXTERNAL_ASSESSMENT,
        severity=severity,
        area=area,
        owner=owner,
        laboratory=quality.active_laboratory(assessment)
        if laboratory is quality.UNCHANGED
        else laboratory,
    )
    _add(actor, assessment, finding, reason, nc=nc)
    return nc


@acting_change
@history.change(propagate_reason=True)
def open_capa(
    *,
    actor,
    assessment,
    expected_revision,
    finding,
    title,
    problem,
    owner=None,
    laboratory=quality.UNCHANGED,
    reason="",
):
    assessment, actor, finding, reason = _lock(
        actor, assessment, expected_revision, finding, reason
    )
    capa = capa_services.raise_capa(
        actor=actor,
        title=title,
        problem=problem,
        # CAPAs group both internal and external findings under Audit finding.
        origin=CapaOrigin.AUDIT,
        owner=owner,
        laboratory=quality.active_laboratory(assessment)
        if laboratory is quality.UNCHANGED
        else laboratory,
    )
    _add(actor, assessment, finding, reason, capa=capa)
    return capa


@acting_change
@history.change
def remove_link(*, actor, assessment, expected_revision, finding, link, reason):
    """Correct the association even after completion or withdrawal. Leave the target intact."""
    assessment, actor, finding, reason = _lock(
        actor, assessment, expected_revision, finding, reason, removing=True
    )
    link = (
        finding.links.select_for_update(of=("self",))
        .filter(pk=getattr(link, "pk", link), removed_at__isnull=True)
        .select_related("nonconformance", "capa")
        .first()
    )
    if link is None:
        raise ValidationError("This record is no longer linked to this finding.")
    link.removed_at, link.removed_by, link.removal_reason = timezone.now(), actor, reason
    link.save(update_fields=["removed_at", "removed_by", "removal_reason"])
    assessment_services._record_change(
        actor,
        assessment,
        assessment_services.LINK_REMOVED,
        reason=reason,
        before={**services.link_payload(link), "number": (link.nonconformance or link.capa).number},
    )
    return link
