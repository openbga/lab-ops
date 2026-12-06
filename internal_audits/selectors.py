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


def staff_programmes(user):
    """Audit programmes: every staff role reads every one (404 while the module is off)."""
    from .models import Programme

    require_role(user, *ROLES)
    require_enabled(MODULE)
    return Programme.objects.all()


def plannable_items(today, current=()):
    """The programme items an audit's plan offers: those an approval has included, not removed,
    of programmes whose period has not ended on `today`; and the items the plan names already
    (`current`, ids), whatever has happened to them since. By programme, then item number."""
    from .models import ProgrammeItem

    offered = Q(removed_at__isnull=True, approved_in__isnull=False, programme__period_to__gte=today)
    return (
        ProgrammeItem.objects.filter(offered | Q(pk__in=list(current)))
        .select_related("programme")
        .order_by("programme__period_from", "programme_id", "number")
    )


def audit_items(audit):
    """The programme items `audit` is planned from now, by programme and item number, each with
    its programme."""
    from .models import ProgrammeItem

    return (
        ProgrammeItem.objects.filter(coverage__audit=audit, coverage__removed_at__isnull=True)
        .select_related("programme")
        .order_by("programme__period_from", "programme_id", "number")
    )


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


# ------------------------------------------------------------------------------ what was examined

WITHDRAWN_FILE = "This file was withdrawn; only a supervisor can download it."
DOWNLOADS_PAGE_SIZE = 25


def examined_rows(user, audit, include_removed=True):
    """What was examined in `audit`, oldest first (with removed rows unless `include_removed` is
    false), each with its target. A ticket only where `user` may open it now: one in a restricted
    category the reader cannot open is left out without a trace. The caller has read the audit
    through staff_audits."""
    from desk.selectors import staff_requests

    from .models import ExaminedRecord

    rows = ExaminedRecord.objects.filter(audit=audit)
    if not include_removed:
        rows = rows.filter(removed_at__isnull=True)
    readable = staff_requests(user).values("pk")
    return (
        rows.filter(Q(request__isnull=True) | Q(request__in=readable))
        .select_related(
            "request",
            "nonconformance",
            "capa",
            "document",
            "version",
            "link",
            "link__system",
            "added_by",
            "removed_by",
        )
        .order_by("added_at", "pk")
    )


def readable_tickets(user, ids):
    """The ids among `ids` of tickets `user` may open now."""
    from desk.selectors import staff_requests

    ids = [pk for pk in ids if pk]
    if not ids:
        return set()
    return set(staff_requests(user).filter(pk__in=ids).values_list("pk", flat=True))


def audit_files(audit):
    """The audit's files, withdrawn ones included, oldest first. The bytes are in another table
    (AuditFileBlob): nothing here loads them. The caller has read the audit through
    staff_audits."""
    from .models import AuditFile

    return (
        AuditFile.objects.filter(audit=audit)
        .select_related("added_by", "withdrawn_by")
        .order_by("added_at", "pk")
    )


def readable_file(user, audit_id, file_id):
    """The file `user` may download, or AuditFile.DoesNotExist (the view's 404): a file of audit
    `audit_id`, read by a staff account while the module is on. A withdrawn file only for a
    supervisor (PermissionDenied for other staff, who can see that it exists). The role and the
    switch are checked before any lookup, so an account without a role learns nothing about which
    files exist."""
    from django.core.exceptions import PermissionDenied

    from desk.permissions import is_supervisor

    from .models import AuditFile

    audits = staff_audits(user)
    audit_file = (
        AuditFile.objects.select_related("audit")
        .filter(pk=file_id, audit_id=audit_id, audit__in=audits)
        .first()
    )
    if audit_file is None:
        raise AuditFile.DoesNotExist
    if audit_file.withdrawn_at is not None and not is_supervisor(user):
        raise PermissionDenied(WITHDRAWN_FILE)
    return audit_file


def file_bytes(audit_file):
    """The bytes of one file the caller has already authorized."""
    from django.core.exceptions import ObjectDoesNotExist

    from .models import AuditFile, AuditFileBlob

    try:
        return AuditFileBlob.objects.values_list("data", flat=True).get(file=audit_file)
    except ObjectDoesNotExist as error:
        raise AuditFile.DoesNotExist from error


def newest_download(audit):
    """The id of the audit's newest file download, or 0: what a first page is drawn as of."""
    from .models import AuditFileDownload

    return (
        AuditFileDownload.objects.filter(audit=audit)
        .order_by("-id")
        .values_list("id", flat=True)
        .first()
    ) or 0


def downloads_page(audit, number, upto):
    """Page `number` (as typed: Django's get_page settles anything else) of the downloads of the
    audit's files with an id up to `upto`, newest first, each with its file and the account as it
    stands now (None for an account no longer there). As for a nonconformance's files, the pages
    of one reading are all drawn as of the first."""
    from django.core.paginator import Paginator

    from .models import AuditFileDownload

    records = (
        AuditFileDownload.objects.filter(audit=audit, id__lte=upto)
        .select_related("file")
        .order_by("-id")
    )
    page = Paginator(records, DOWNLOADS_PAGE_SIZE).get_page(number)
    rows = list(page.object_list)
    accounts = get_user_model().objects.in_bulk({row.account_id for row in rows})
    for row in rows:
        row.person = accounts.get(row.account_id)
    page.object_list = rows
    return page


def examining(link):
    """The audits that list `link` as examined now or did, oldest first, with their rows: for the
    link's own page, whose reader the caller has checked (module_on_for)."""
    from .models import ExaminedRecord

    return (
        ExaminedRecord.objects.filter(link=link)
        .select_related("audit", "added_by", "removed_by")
        .order_by("added_at", "pk")
    )


def module_on_for(user, request=None):
    """Whether pages outside the module (a record's link page) show its records to `user`; with
    `request`, in that request's one reading of the switch (core.modules.states_for)."""
    from accounts.roles import has_role
    from core.modules import enabled_for, is_enabled

    return has_role(user, *ROLES) and (
        enabled_for(request, MODULE) if request is not None else is_enabled(MODULE)
    )
