"""Reads of CAPAs. Every page, list and lookup of CAPAs starts here: the reader must be a staff
account and the nonconformance module on (404 otherwise, so the addresses do not exist while it
is off). Every staff role reads every CAPA, its plan, its approved revisions, its signed closings,
its actions' evidence, its effectiveness checks and the nonconformances linked to it (every staff
role reads every nonconformance). Every staff role downloads its evidence files, a withdrawn one
supervisors only."""

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from accounts.roles import require_staff
from attachments import scanning
from core import signoffs
from core.models import SignOffMeaning
from core.modules import require_enabled
from desk.permissions import is_supervisor

from . import signing
from .models import (
    CAPA_ACTIVE_STATUSES,
    Capa,
    CapaAction,
    CapaActionExtension,
    CapaActionState,
    CapaCheck,
    CapaClosing,
    CapaEvidenceDownload,
    CapaEvidenceFile,
    CapaEvidenceFileBlob,
    CapaEvidenceLink,
    CapaLink,
    ExtensionState,
    ExternalLink,
    PlanApproval,
)

MODULE = "nonconformance"
SIGNED_RECORD = "nonconformance.capa"  # capa_services.SIGNED_RECORD
UNFINISHED = (CapaActionState.PLANNED, CapaActionState.OPEN)


def staff_capas(user):
    require_staff(user)
    require_enabled(MODULE)
    return Capa.objects.all()


def staff_actions(user):
    """Actions of every CAPA, for the CAPA actions list."""
    require_staff(user)
    require_enabled(MODULE)
    return CapaAction.objects.all()


def active(capas):
    return capas.filter(status__in=CAPA_ACTIVE_STATUSES)


def overdue_actions(actions, today=None):
    """Open actions whose due date has passed (laboratory dates, selectors.laboratory_today)."""
    from .selectors import laboratory_today

    today = today or laboratory_today()
    return actions.filter(state=CapaActionState.OPEN, due_on__lt=today)


def to_verify(actions):
    """Actions marked done and waiting for someone to verify them, on CAPAs that are not closed (a
    CAPA closed before verification existed keeps its done actions as they were)."""
    return actions.filter(state=CapaActionState.DONE, capa__status__in=CAPA_ACTIVE_STATUSES)


def for_verification(actions, user):
    """The reader must work the CAPA and be independent (capa_services.verify_refusal)."""
    pending = to_verify(actions).exclude(Q(owner=user) | Q(finished_by=user))
    return pending if is_supervisor(user) else pending.filter(capa__owner=user)


def _waiting():
    return CapaActionExtension.objects.filter(action=OuterRef("pk"), state=ExtensionState.ASKED)


def extension_waiting(actions):
    """Actions with a request for more time waiting for a decision."""
    return actions.filter(Exists(_waiting()))


def extension_decisions(user):
    """Requests awaiting an independent decision (capa_services.decide_refusal).
    The caller has checked that the reader is a supervisor."""
    return CapaActionExtension.objects.filter(
        state=ExtensionState.ASKED, action__capa__status__in=CAPA_ACTIVE_STATUSES
    ).exclude(Q(asked_by=user) | Q(action__owner=user))


def for_extension_decision(actions, user):
    """One waiting request per action, for another supervisor (capa_services.decide_refusal)."""
    if not is_supervisor(user):
        return actions.none()
    return actions.filter(pk__in=extension_decisions(user).values("action_id"))


def with_waiting_extension(actions):
    """Annotate `has_waiting_extension` for list rows."""
    return actions.annotate(has_waiting_extension=Exists(_waiting()))


def extensions_of(capa):
    """Every request for more time on the CAPA's actions, newest first."""
    return (
        CapaActionExtension.objects.filter(action__capa=capa)
        .select_related("action", "action__owner", "asked_by", "decided_by")
        .order_by("-asked_at", "-pk")
    )


def with_action_flags(capas, today=None):
    """Annotate `has_overdue_actions` for list rows."""
    today = today or timezone.localdate()
    open_actions = CapaAction.objects.filter(
        capa=OuterRef("pk"), state=CapaActionState.OPEN, due_on__lt=today
    )
    return capas.annotate(has_overdue_actions=Exists(open_actions))


def mine(capas, user):
    """CAPAs `user` owns or has an unfinished action on."""
    holds = CapaAction.objects.filter(capa=OuterRef("pk"), state__in=UNFINISHED, owner=user)
    return capas.filter(Q(owner=user) | Exists(holds))


def overdue(capas, today=None):
    today = today or timezone.localdate()
    late = CapaAction.objects.filter(
        capa=OuterRef("pk"), state=CapaActionState.OPEN, due_on__lt=today
    )
    return capas.filter(Exists(late))


def linked_nonconformances(capa, include_removed=False):
    """The CAPA's links to nonconformances, oldest first, current ones only unless
    `include_removed`."""
    rows = CapaLink.objects.filter(capa=capa)
    if not include_removed:
        rows = rows.filter(removed_at__isnull=True)
    return rows.select_related("nonconformance", "added_by").order_by("added_at", "pk")


def nonconformance_records(capa):
    """Current references on the nonconformances this CAPA still answers, separate from evidence."""
    return (
        ExternalLink.objects.filter(
            nonconformance__capa_links__capa=capa,
            nonconformance__capa_links__removed_at__isnull=True,
            removed_at__isnull=True,
            link__is_person=False,
        )
        .select_related("nonconformance", "link__system")
        .order_by("added_at", "pk")
    )


def capas_of(nc, include_removed=False):
    """A nonconformance's links to CAPAs, oldest first (current ones unless `include_removed`)."""
    rows = CapaLink.objects.filter(nonconformance=nc)
    if not include_removed:
        rows = rows.filter(removed_at__isnull=True)
    return rows.select_related("capa", "capa__owner", "added_by").order_by("added_at", "pk")


def approvals(capa):
    """The CAPA's approved plan revisions, newest first, each with `sign_off` (core.models.
    SignOff), `signed` (what it signed, a dict) and `intact` (approval_holds)."""
    rows = list(PlanApproval.objects.filter(capa=capa).order_by("-number"))
    sign_offs = {
        row.pk: row
        for row in signoffs.SignOff.objects.filter(pk__in=[row.sign_off_id for row in rows])
    }
    for row in rows:
        row.sign_off = sign_offs.get(row.sign_off_id)
        row.intact = approval_holds(row, row.sign_off, capa)
        row.signed = signoffs.signed(row.sign_off) if row.intact else {}
    return rows


def approval_holds(approval, sign_off, capa):
    """Whether a stored approval's sign-off is what approving it wrote: intact (its checksum and
    columns match), an approval (meaning Approved) of this CAPA, whose signed facts name this CAPA
    and this revision number. Anything else stored there is not shown as signed."""
    if sign_off is None or (sign_off.record_type, sign_off.record_id) != (SIGNED_RECORD, capa.pk):
        return False
    if sign_off.meaning != SignOffMeaning.APPROVED or not signoffs.intact(sign_off):
        return False
    if sign_off.version == 2 and sign_off.kind != "capa_plan":
        return False
    record = signoffs.signed(sign_off).get("record")
    if not isinstance(record, dict) or not isinstance(record.get("capa"), dict):
        return False
    number, signed_capa = record.get("plan_revision"), record["capa"].get("id")
    return (
        type(number) is int
        and number == approval.number
        and type(signed_capa) is int
        and signed_capa == capa.pk
    )


def signed_decisions(capa):
    rows = list(capa.signed_decisions.select_related("action", "sign_off"))
    for row in rows:
        row.intact = signing.decision_holds(row)
        row.signed = signoffs.signed(row.sign_off)["record"] if row.intact else {}
    return rows


def checks_of(capa):
    """The effectiveness checks recorded on the CAPA, oldest first, with who recorded each."""
    return CapaCheck.objects.filter(capa=capa).select_related("checked_by").order_by("number")


def closings(capa):
    """The CAPA's signed closings, newest first, each with `sign_off`, `signed` (what it signed:
    the CAPA as closed and the closing note) and `intact` (signing.closing_holds)."""
    return signing.closings(CapaClosing.objects.filter(capa=capa), SIGNED_RECORD, capa.pk, "capa")


# ------------------------------------------------------------------------------ evidence

WITHDRAWN_FILE = "This file was withdrawn; only a supervisor can download it."
DOWNLOADS_PAGE_SIZE = 25


def evidence_files(capa):
    """The evidence files of every action of `capa`, withdrawn ones included, oldest first. The
    bytes are in another table (CapaEvidenceFileBlob): nothing here loads them. The caller has read
    the CAPA through staff_capas."""
    return scanning.with_scan_state(
        CapaEvidenceFile.objects.filter(action__capa=capa)
        .select_related("added_by", "withdrawn_by")
        .order_by("added_at", "pk")
    )


def evidence_links(capa, include_removed=False):
    """The records linked as evidence to every action of `capa`, oldest first, current ones only
    unless `include_removed`."""
    rows = CapaEvidenceLink.objects.filter(action__capa=capa)
    if not include_removed:
        rows = rows.filter(removed_at__isnull=True)
    return rows.select_related("link", "link__system", "added_by", "removed_by").order_by(
        "added_at", "pk"
    )


def evidence_of(capa):
    """{action id: (files, records)}: each action's evidence files (withdrawn ones included) and
    its records linked now, oldest first, for the CAPA's page and its forms."""
    found = {}
    for row in evidence_files(capa):
        found.setdefault(row.action_id, ([], []))[0].append(row)
    for row in evidence_links(capa):
        found.setdefault(row.action_id, ([], []))[1].append(row)
    return found


def readable_evidence_file(user, capa_id, file_id):
    """The evidence file `user` may download, or CapaEvidenceFile.DoesNotExist (the view's 404): a
    file of an action of CAPA `capa_id`, read by a staff account while the module is on. A
    withdrawn file only for a supervisor (PermissionDenied for other staff, who can see that it
    exists). The role and the switch are checked before any lookup, so an account without a role
    learns nothing about which files exist."""
    capas = staff_capas(user)
    evidence_file = (
        CapaEvidenceFile.objects.select_related("action", "action__capa")
        .filter(pk=file_id, action__capa_id=capa_id, action__capa__in=capas)
        .first()
    )
    if evidence_file is None:
        raise CapaEvidenceFile.DoesNotExist
    if evidence_file.withdrawn_at is not None and not is_supervisor(user):
        raise PermissionDenied(WITHDRAWN_FILE)
    return evidence_file


def evidence_file_bytes(evidence_file):
    """The bytes of one evidence file the caller has already authorized."""
    try:
        data = CapaEvidenceFileBlob.objects.values_list("data", flat=True).get(file=evidence_file)
    except ObjectDoesNotExist as error:
        raise CapaEvidenceFile.DoesNotExist from error
    scanning.require_available(evidence_file, data)
    return data


def newest_evidence_download(capa):
    """The id of the CAPA's newest evidence download, or 0: what a first page is drawn as of."""
    return (
        CapaEvidenceDownload.objects.filter(capa=capa)
        .order_by("-id")
        .values_list("id", flat=True)
        .first()
    ) or 0


def evidence_downloads_page(capa, number, upto):
    """Page `number` (as typed: Django's get_page settles anything else) of the downloads of the
    CAPA's evidence files with an id up to `upto`, newest first, each with its file and action and
    the account as it stands now (None for an account no longer there). As for a nonconformance's
    files (selectors.downloads_page), the pages of one reading are all drawn as of the first."""
    from accounts.models import User

    records = (
        CapaEvidenceDownload.objects.filter(capa=capa, id__lte=upto)
        .select_related("file", "file__action")
        .order_by("-id")
    )
    page = Paginator(records, DOWNLOADS_PAGE_SIZE).get_page(number)
    rows = list(page.object_list)
    scanning.preload(row.file for row in rows)
    accounts = User.objects.in_bulk({row.account_id for row in rows})
    for row in rows:
        row.person = accounts.get(row.account_id)
    page.object_list = rows
    return page


def carrying(link):
    """The CAPA actions that carry `link` as evidence now or did, oldest first, with their rows:
    for the link's own page, whose reader the caller has checked (selectors.module_on_for)."""
    return (
        CapaEvidenceLink.objects.filter(link=link)
        .select_related("action", "action__capa", "added_by", "removed_by")
        .order_by("added_at", "pk")
    )
