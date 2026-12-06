"""Reads of internal audits. Every page and list of the module starts here: the module must be on
(404 otherwise, so its addresses do not exist while it is off) and the reader a staff account with
a laboratory role (403 otherwise). Every staff role reads every audit, its checklist and its
findings."""

from django.contrib.auth import get_user_model
from django.db.models import Count, Exists, OuterRef, Q

from accounts.roles import AUDIT_CAPABILITY, ROLES, direct_grants, require_role
from core.modules import require_enabled
from desk.permissions import SUPERVISOR_ROLES

from .models import ACTIVE_STATUSES, AuditAuditor, Finding
from .services import MODULE


def staff_audits(user):
    from .models import Audit

    require_role(user, *ROLES)
    require_enabled(MODULE)
    return Audit.objects.all()


def staff_findings(user):
    require_role(user, *ROLES)
    require_enabled(MODULE)
    return Finding.objects.all()


def active(audits):
    return audits.filter(status__in=ACTIVE_STATUSES)


def mine(audits, user):
    """Audits the reader is an auditor on, or the manager named on."""
    named = AuditAuditor.objects.filter(
        audit=OuterRef("pk"), user_id=user.pk, removed_at__isnull=True
    )
    return audits.filter(Q(Exists(named)) | Q(manager_id=user.pk))


def with_finding_counts(audits, today):
    """Each audit with its findings not withdrawn (finding_count), those still open
    (open_finding_count) and those open past their response date (overdue_finding_count)."""
    live = Q(findings__withdrawn_at__isnull=True)
    open_ = live & Q(findings__closed_at__isnull=True)
    return audits.annotate(
        finding_count=Count("findings", filter=live, distinct=True),
        open_finding_count=Count("findings", filter=open_, distinct=True),
        overdue_finding_count=Count(
            "findings", filter=open_ & Q(findings__respond_by__lt=today), distinct=True
        ),
    )


def open_findings(findings):
    return findings.filter(withdrawn_at__isnull=True, closed_at__isnull=True)


def overdue_findings(findings, today):
    return open_findings(findings).filter(respond_by__lt=today)


def answering_links(request, *, nc=None, capa=None):
    """The records' side of FindingLink: the findings `nc` or `capa` answers now (live links),
    oldest first, each with its finding, its audit and `code` (`AUD-000123-F2`). None while the
    internal audits module is off, in the request's one reading of the switches. The reader of a
    nonconformance or CAPA reads audits: every staff role reads both."""
    from core.modules import enabled_for

    from .models import FindingLink, finding_code

    if not enabled_for(request, MODULE):
        return []
    links = FindingLink.objects.filter(removed_at__isnull=True).select_related("finding__audit")
    links = links.filter(nonconformance=nc) if nc is not None else links.filter(capa=capa)
    rows = list(links.order_by("added_at", "pk"))
    for link in rows:
        link.code = finding_code(link.finding.audit.number, link.finding.number)
    return rows


def eligible_auditors():
    """Active staff accounts that may be named as auditors: supervisors (the admin role does a
    supervisor's work) and holders of Can conduct internal audits, directly while the grant has
    not ended or through a group. The service checks each person again when the plan is saved."""
    users = get_user_model().objects.filter(is_active=True, client__isnull=True)
    granted = direct_grants(
        permission__codename=AUDIT_CAPABILITY, permission__content_type__app_label="accounts"
    ).values("user_id")
    return (
        users.filter(
            Q(groups__name__in=[*SUPERVISOR_ROLES, "admin"])
            | Q(pk__in=granted)
            | Q(
                groups__permissions__codename=AUDIT_CAPABILITY,
                groups__permissions__content_type__app_label="accounts",
            )
        )
        .filter(groups__name__in=ROLES)
        .distinct()
        .order_by("first_name", "last_name", "username")
    )
