"""Incident records stay within the supervisor's current ordinary scope."""

from django.db.models import Exists, OuterRef, Q

from accounts.roles import require_role
from core import modules
from desk.selectors import staff_requests
from links.models import ExternalSystem, LinkAttachment
from nonconformance.capa_selectors import staff_capas
from nonconformance.selectors import staff_nonconformances
from region_access.scope import unrestricted_regions

from .incident_models import Incident, IncidentRevision
from .permissions import require_worker


def supervisor(user):
    current = require_worker(user)
    require_role(current, "supervisor")
    return current


def may_record_standalone(user):
    current = supervisor(user)
    return type(current).objects.filter(unrestricted_regions(current), pk=current.pk).exists()


def incidents(user):
    current = supervisor(user)
    return Incident.objects.filter(
        (Q(ticket=None) & unrestricted_regions(current)) | Q(ticket__in=staff_requests(current))
    )


def latest(user):
    later = IncidentRevision.objects.filter(
        incident_id=OuterRef("incident_id"), revision__gt=OuterRef("revision")
    )
    return IncidentRevision.objects.filter(
        ~Exists(later), incident__in=incidents(user)
    ).select_related("incident__ticket")


def history(user, incident_id):
    return (
        IncidentRevision.objects.filter(incident__in=incidents(user), incident_id=incident_id)
        .select_related("actor", "assessed_by", "incident__ticket")
        .order_by("revision")
    )


def systems(previous):
    """Choices for an authorized form, including systems retained from the last revision."""
    allowed = Q(is_active=True)
    if previous:
        allowed |= Q(pk__in=previous.records.values("system_id"))
    return ExternalSystem.objects.filter(allowed)


def attachments(ticket, previous):
    """Only the authorized ticket's own references. Prior selections may be retained."""
    if ticket is None:
        return LinkAttachment.objects.none()
    allowed = Q(removed_at=None)
    if previous:
        allowed |= Q(pk__in=previous.records.values("attachment_id"))
    return LinkAttachment.objects.filter(
        allowed, request=ticket, is_person=False, link__is_person=False
    ).select_related("link__system")


def quality_record(user, row):
    if row and modules.is_enabled("nonconformance"):
        if row.nonconformance_id:
            return staff_nonconformances(user).get(pk=row.nonconformance_id)
        if row.capa_id:
            return staff_capas(user).get(pk=row.capa_id)
    return None
