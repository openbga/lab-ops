"""Reads of CAPAs. Every page, list and lookup of CAPAs starts here: the reader must be a staff
account and the nonconformance module on (404 otherwise, so the addresses do not exist while it
is off). Every staff role reads every CAPA, its plan, its approved revisions, its signed closings
and the nonconformances linked to it (every staff role reads every nonconformance)."""

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from accounts.roles import require_staff
from core import signoffs
from core.models import SignOffMeaning
from core.modules import require_enabled

from . import signing
from .models import (
    CAPA_ACTIVE_STATUSES,
    Capa,
    CapaAction,
    CapaActionExtension,
    CapaActionState,
    CapaClosing,
    CapaLink,
    ExtensionState,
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
    """Open actions whose due date has passed (laboratory dates)."""
    today = today or timezone.localdate()
    return actions.filter(state=CapaActionState.OPEN, due_on__lt=today)


def to_verify(actions):
    """Actions marked done and waiting for someone to verify them, on CAPAs that are not closed (a
    CAPA closed before verification existed keeps its done actions as they were)."""
    return actions.filter(state=CapaActionState.DONE, capa__status__in=CAPA_ACTIVE_STATUSES)


def _waiting():
    return CapaActionExtension.objects.filter(action=OuterRef("pk"), state=ExtensionState.ASKED)


def extension_waiting(actions):
    """Actions with a request for more time waiting for a decision."""
    return actions.filter(Exists(_waiting()))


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


def closings(capa):
    """The CAPA's signed closings, newest first, each with `sign_off`, `signed` (what it signed:
    the CAPA as closed and the closing note) and `intact` (signing.closing_holds)."""
    return signing.closings(CapaClosing.objects.filter(capa=capa), SIGNED_RECORD, capa.pk, "capa")
