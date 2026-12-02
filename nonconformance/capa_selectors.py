"""Reads of CAPAs. Every page, list and lookup of CAPAs starts here: the reader must be a staff
account and the nonconformance module on (404 otherwise, so the addresses do not exist while it
is off). Every staff role reads every CAPA, its plan, its approved revisions and the
nonconformances linked to it (every staff role reads every nonconformance)."""

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from accounts.roles import require_staff
from core import signoffs
from core.modules import require_enabled

from .models import (
    CAPA_ACTIVE_STATUSES,
    Capa,
    CapaAction,
    CapaActionState,
    CapaLink,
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
    SignOff), `signed` (what it signed, a dict) and `intact` (its checksum and columns match, and
    it names this CAPA and this revision)."""
    rows = list(PlanApproval.objects.filter(capa=capa).order_by("-number"))
    sign_offs = {
        row.pk: row
        for row in signoffs.SignOff.objects.filter(pk__in=[row.sign_off_id for row in rows])
    }
    for row in rows:
        row.sign_off = sign_offs.get(row.sign_off_id)
        row.intact = (
            row.sign_off is not None
            and row.sign_off.record_type == SIGNED_RECORD
            and row.sign_off.record_id == capa.pk
            and signoffs.intact(row.sign_off)
            and signoffs.signed(row.sign_off)["record"].get("plan_revision") == row.number
        )
        row.signed = signoffs.signed(row.sign_off) if row.intact else {}
    return rows
