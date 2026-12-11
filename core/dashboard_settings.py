"""The laboratory's settings for the figures on the dashboards (core.dashboards).

The laboratory chooses how many whole days pass before My work flags tickets waiting on the
client and Desk oversight flags complaints without a decision.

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
COMPLAINT_DAYS_MIN, COMPLAINT_DAYS_MAX = 1, 60
_UNCHANGED = object()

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


def _days(field, value, lower, upper):
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValidationError({field: "Enter a whole number of days."})
    if not lower <= value <= upper:
        raise ValidationError({field: f"Choose from {lower} to {upper} days."})
    return value


@transaction.atomic
def save_settings(
    *, actor, waiting_on_client_days, complaint_days=_UNCHANGED, expected_revision, reason
):
    """Save the dashboard thresholds together and audit each changed value.
    Returns (settings, changed).

    `expected_revision` is the revision the form showed (0 for settings never saved): a change
    saved in between refuses this one. A save that changes nothing records nothing."""
    current_account = hold_actor(actor)  # before any other lock (accounts.acting)
    if current_account is None or not can_manage(current_account):
        raise PermissionDenied("Your role does not permit this action.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    values = {
        "waiting_on_client_days": _days(
            "waiting_on_client_days", waiting_on_client_days, WAITING_DAYS_MIN, WAITING_DAYS_MAX
        )
    }
    if complaint_days is not _UNCHANGED:
        values["complaint_days"] = _days(
            "complaint_days", complaint_days, COMPLAINT_DAYS_MIN, COMPLAINT_DAYS_MAX
        )
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", list(SETTINGS_LOCK))
    stored = DashboardSettings.objects.select_for_update().filter(pk=1).first()
    if stored is None:
        stored = DashboardSettings(pk=1)
    if expected_revision is None or stored.revision != expected_revision:
        raise ValidationError(STALE)
    after = {key: value for key, value in values.items() if getattr(stored, key) != value}
    if not after:
        return stored, False
    before = {key: getattr(stored, key) for key in after}
    for key, value in after.items():
        setattr(stored, key, value)
    stored.revision += 1
    stored.save()
    record_event(
        actor=current_account,
        action=ACTION,
        obj=stored,
        before=before,
        after=after,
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
