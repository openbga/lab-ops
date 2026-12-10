"""The laboratory's settings for the figures on the dashboards (core.dashboards).

Today one setting: after how many days a ticket waiting on the client counts as waiting too long on
My work (7 until an administrator changes it, from 1 to 90). The product ships 7 as a starting
point, not as a rule: how long a laboratory lets a request wait on its client before chasing it
is its own choice.

The admin role changes the settings on the Dashboard settings page, with a reason. A save holds
the acting account (accounts.acting), takes the settings' lock, checks the revision the form showed
and the role as the account is held, and records one audit event with the settings before and
after. The dashboard reads the settings once per page, in the reading it counts in.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from accounts.acting import hold_actor
from accounts.roles import has_role

from .audit import record_event
from .models import AuditEvent, DashboardSettings

MANAGER_ROLES = ("admin",)
ACTION = "lab.dashboard_settings_changed"
WAITING_DAYS_MIN, WAITING_DAYS_MAX = 1, 90
# The advisory lock (PostgreSQL's two-key form) a save of the settings takes. First keys 19553 to
# 19566 name other locks (accounts.acting, core.reveal_confirmation, audit_review and their
# neighbours).
SETTINGS_LOCK = (19567, 0)
STALE = (
    "The dashboard settings were changed after you opened this form. Your input has been kept: "
    "compare it with the settings as they now stand, then save again."
)


def can_manage(user):
    return has_role(user, *MANAGER_ROLES)


def current():
    """The settings as they stand: the saved row, or an unsaved one with the starting values
    (revision 0)."""
    return DashboardSettings.objects.filter(pk=1).first() or DashboardSettings(pk=1)


def _days(value):
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValidationError({"waiting_on_client_days": "Enter a whole number of days."})
    if not WAITING_DAYS_MIN <= value <= WAITING_DAYS_MAX:
        raise ValidationError(
            {
                "waiting_on_client_days": (
                    f"Choose from {WAITING_DAYS_MIN} to {WAITING_DAYS_MAX} days."
                )
            }
        )
    return value


@transaction.atomic
def save_settings(*, actor, waiting_on_client_days, expected_revision, reason):
    """Set after how many days a ticket waiting on the client counts as waiting too long, with a
    reason. Returns (settings, changed).

    `expected_revision` is the revision the form showed (0 for settings never saved): a change
    saved in between refuses this one. A save that changes nothing records nothing."""
    current_account = hold_actor(actor)  # before any other lock (accounts.acting)
    if current_account is None or not can_manage(current_account):
        raise PermissionDenied("Your role does not permit this action.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    days = _days(waiting_on_client_days)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", list(SETTINGS_LOCK))
    stored = DashboardSettings.objects.select_for_update().filter(pk=1).first()
    if stored is None:
        stored = DashboardSettings(pk=1)
    if expected_revision is None or stored.revision != expected_revision:
        raise ValidationError(STALE)
    if stored.waiting_on_client_days == days:
        return stored, False
    before = {"waiting_on_client_days": stored.waiting_on_client_days}
    stored.waiting_on_client_days = days
    stored.revision += 1
    stored.save()
    record_event(
        actor=current_account,
        action=ACTION,
        obj=stored,
        before=before,
        after={"waiting_on_client_days": days},
        reason=reason,
    )
    return stored, True


HISTORY_SHOWN = 20


def history(limit=HISTORY_SHOWN):
    """The newest changes to the settings, newest first."""
    return (
        AuditEvent.objects.filter(action=ACTION)
        .select_related("actor")
        .order_by("-occurred_at", "-id")[:limit]
    )


def history_count():
    """How many times the settings were changed."""
    return AuditEvent.objects.filter(action=ACTION).count()
