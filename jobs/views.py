"""The Scheduled jobs page and its settings form (administrators only; the service checks again).

The overview reads jobs.selectors: each job's last run, the settings, and the email notices that
need attention. A notice names its ticket, and who it was for, only when the reader may open the
ticket (selectors.notices_needing_attention)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse

from accounts.roles import require_role
from region_access.scope import unrestricted_regions

from . import selectors
from .forms import JobSettingsForm
from .models import JobOutcome, NoticeStatus
from .outbox import mail_enabled
from .services import update_settings

TITLE = "Scheduled jobs"
SETTINGS_TITLE = "Edit scheduled job settings"

# What a notice was about, by event code (the keys of desk.notifications.PHRASES, then the
# events of accounts.security_notices).
EVENT_LABELS = {
    "reply": "Reply",
    "waiting_client": "Waiting on client",
    "resolved": "Resolved",
    "duplicate_closed": "Ticket closed as a duplicate",
    "assigned": "Assigned",
    "client_reply": "Client reply",
    "follow_reply": "Reply on a followed ticket",
    "follow_status": "Status changed on a followed ticket",
    "follow_assignment": "Assignment changed on a followed ticket",
    "mentioned": "Mention in an internal note",
    "rule_matched": "Ticket rule matched",
    "first_response_breached": "First-response target passed",
    "resolution_breached": "Resolution target passed",
    "pickup_missed": "Pickup window missed",
    "password_marked_compromised": "Password marked as compromised",
    "authenticator_removed": "Authenticator removed",
    "authenticator_added": "Authenticator added",
    "authenticator_renamed": "Passkey or security key renamed",
    "recovery_codes_replaced": "New recovery codes",
    "approval_asked": "Decision needed",
    "due_reminder": "Due reminder",
    "due_overdue": "Overdue work",
    "approval_reminder": "Decision reminder",
    "approval_overdue": "Decision overdue",
    "approval_approved": "Request approved",
    "approval_declined": "Request declined",
    "approval_waiting": "Waiting for a decision",
    "task_assigned": "Task assigned",
    "emergency_access": "Emergency access used",
    "emergency_ticket": "Emergency access used to open a restricted ticket",
    "client_notice_available": "Client notice available",
    "trend_reached": "Trend reached",
    "possible_recurrence": "Possible recurrence of a closed CAPA",
}

# A job's last-run counts in words: key -> (one, many). Keys not listed are left out.
COUNT_WORDS = {
    "created": ("checklist run created", "checklist runs created"),
    "generated": ("pickup ticket opened", "pickup tickets opened"),
    "missed": ("pickup window missed", "pickup windows missed"),
    "unavailable": ("pickup schedule unavailable", "pickup schedules unavailable"),
    "closed": ("ticket closed", "tickets closed"),
    "kept_open": (
        "ticket kept open until its complaint review",
        "tickets kept open until their complaint review",
    ),
    "breaches": ("target passed", "targets passed"),
    "notices": ("notice recorded", "notices recorded"),
    "sent": ("notice sent", "notices sent"),
    "retrying": ("notice to retry", "notices to retry"),
    "failed": ("notice failed", "notices failed"),
    "not_sent": ("notice not sent", "notices not sent"),
    "snapshots_removed": ("snapshot removed", "snapshots removed"),
    "files_clean": ("file passed the scan", "files passed the scan"),
    "files_quarantined": ("file quarantined", "files quarantined"),
    "files_pending": ("file awaiting a scan", "files awaiting a scan"),
    "signatures_checked": ("signed row checked", "signed rows checked"),
    "signature_discrepancies": ("signature discrepancy found", "signature discrepancies found"),
    "audit_seals_checked": ("audit seal in the chain", "audit seals in the chain"),
    "audit_records_checked": ("record covered by a seal", "records covered by a seal"),
    "audit_records_sealed": ("audit record newly sealed", "audit records newly sealed"),
    "audit_records_pending": ("audit record awaiting a seal", "audit records awaiting a seal"),
    "kept_removed": ("kept copy of typing removed", "kept copies of typing removed"),
    "ticket_rules": ("ticket rule checked", "ticket rules checked"),
    "due_reminders": ("due reminder", "due reminders"),
    "due_escalations": ("overdue item escalated", "overdue items escalated"),
    "reminders": ("approval reminder", "approval reminders"),
    "escalations": ("late decision", "late decisions"),
    "rules": ("trend rule counted", "trend rules counted"),
    "trends": ("trend reached", "trends reached"),
    "busy": ("left for the next run", "left for the next run"),
    "still_due": ("notice still due", "notices still due"),
    "left_for_next_run": (
        "notice left for the next run (the mail server failed three times in a row)",
        "notices left for the next run (the mail server failed three times in a row)",
    ),
}

POLL_COUNT_WORDS = {
    "processed": ("message recorded", "messages recorded"),
    "held": ("message held", "messages held"),
    "ignored": ("message ignored", "messages ignored"),
    "oversized": ("message over the size limit", "messages over the size limit"),
    "failed": ("message to retry", "messages to retry"),
    "ambiguous": ("ambiguous mailbox identifier", "ambiguous mailbox identifiers"),
}

OUTCOMES = {
    JobOutcome.SUCCEEDED: ("Succeeded", "success"),
    JobOutcome.FAILED: ("Failed", "danger"),
    JobOutcome.RUNNING: ("Running", "progress"),
}


def require_admin(user):
    require_role(user, "admin")


def counts_text(counts, words=COUNT_WORDS):
    """'3 tickets closed, 1 left for the next run', or 'Nothing to do'."""
    parts = []
    for key, (one, many) in words.items():
        value = int((counts or {}).get(key) or 0)
        if value:
            parts.append(f"{value} {one if value == 1 else many}")
    return ", ".join(parts) or "Nothing to do"


def _job(row, all_regions):
    state = row.state
    outcome = OUTCOMES.get(state.last_outcome) if state and not row.never_run else None
    did = ""
    if state and state.last_outcome == JobOutcome.SUCCEEDED:
        # Last-run totals contain no ticket ids from which to count a reader's share.
        if all_regions or row.job.name == "remove_kept_typing":
            words = POLL_COUNT_WORDS if row.job.name == "poll_ticket_mail" else COUNT_WORDS
            did = counts_text(state.last_counts, words)
        else:
            did = "Requires access to every region"
    return {
        "label": row.job.label,
        "summary": row.job.summary,
        "started_at": None if row.never_run else state.last_started_at,
        "outcome": outcome[0] if outcome else "",
        "tone": outcome[1] if outcome else "",
        "error": state.last_error if row.failed else "",
        "failures": state.consecutive_failures if row.failed else 0,
        "did": did,
    }


def recipient_label(user):
    """Who a notice was for: the full name, else the username, never anything that holds an
    email address (an account can use its address as its username, or type it as its name):
    then "Account" and its number."""
    for label in (user.get_full_name(), user.username):
        if label and "@" not in label:
            return label
    return f"Account {user.pk}"


def _notice(notice):
    from accounts.security_notices import TOPIC as ACCOUNT_TOPIC

    trend_id = getattr(notice, "trend_id", None)  # set by notices_needing_attention
    capa_id = getattr(notice, "capa_id", None)  # likewise
    named = notice.ticket_id is not None or trend_id is not None or capa_id is not None
    recipient = notice.recipient
    return {
        "created_at": notice.created_at,
        "ticket_id": notice.ticket_id,
        "trend_id": trend_id,
        "capa_id": capa_id,
        # A notice to a person about their own sign-in factors (accounts.security_notices): about
        # no ticket, and the page does not say whose account it was.
        "account": notice.topic == ACCOUNT_TOPIC,
        "reference": notice.reference if named else "",
        "recipient": recipient_label(recipient) if named else "",
        "events": ", ".join(EVENT_LABELS.get(code, "Other") for code in notice.events),
        "failed": notice.status == NoticeStatus.FAILED,
        "attempts": notice.attempts,
        "last_error": notice.last_error,
        "next_attempt_at": notice.next_attempt_at
        if notice.status == NoticeStatus.WAITING
        else None,
    }


@login_required
def overview(request):
    from accounts.models import User

    require_admin(request.user)
    rows = selectors.job_rows()
    all_regions = User.objects.filter(
        unrestricted_regions(request.user), pk=request.user.pk
    ).exists()
    status, latest = selectors.scheduler_status(rows)
    return render(
        request,
        "jobs/overview.html",
        {
            "page_title": TITLE,
            "scheduler": status,
            "latest_start": latest,
            "jobs": [_job(row, all_regions) for row in rows],
            "settings": selectors.current_settings(),
            "counts": selectors.notice_counts(request.user),
            "notices": [_notice(n) for n in selectors.notices_needing_attention(request.user)],
            "mail_enabled": mail_enabled(),
        },
    )


@login_required
def settings_edit(request):
    require_admin(request.user)
    current = selectors.current_settings()
    overview_url = reverse("jobs:overview")
    form = JobSettingsForm(
        request.POST or None,
        initial={
            "close_resolved_after_days": current.close_resolved_after_days,
            "expected_revision": current.revision,
        },
    )
    if request.method == "POST" and form.is_valid():
        try:
            changed = update_settings(
                actor=request.user,
                expected_revision=form.cleaned_data["expected_revision"],
                close_resolved_after_days=form.cleaned_data["close_resolved_after_days"],
            )
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for name, errors in exc.message_dict.items():
                    form.add_error(name if name in form.fields else None, errors)
            else:
                form.add_error(None, exc)
        else:
            messages.success(request, "Settings saved." if changed else "No changes to save.")
            return redirect(overview_url)
    return render(
        request,
        "jobs/settings_form.html",
        {
            "page_title": SETTINGS_TITLE,
            "form": form,
            "crumbs": [(TITLE, overview_url), (SETTINGS_TITLE, None)],
            "cancel_url": overview_url,
        },
    )
