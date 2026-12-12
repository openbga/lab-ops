"""What the scheduled jobs are, and which code words each kind of notice.

Later work adds its periodic job to JOBS and its notices to NOTICE_TOPICS; the one command
(`manage.py run_scheduled_jobs`) runs them all.
"""

from dataclasses import dataclass

from django.utils.module_loading import import_string

AUDIT_SEAL_JOB_NAME = "seal_audit_records"


@dataclass(frozen=True)
class Job:
    name: str  # stable key, stored in JobState
    label: str  # what administrators see
    summary: str  # one sentence on what a run does
    path: str  # dotted path of `function(now) -> dict of counts`

    @property
    def function(self):
        return import_string(self.path)


# In run order: jobs that record notices come before the one that sends them.
JOBS = (
    Job(
        "close_resolved_tickets",
        "Close resolved tickets",
        "Closes tickets resolved longer ago than the laboratory's period. Off until one is set.",
        "desk.jobs.close_resolved_tickets",
    ),
    Job(
        "service_target_breaches",
        "Service target breaches",
        "Tells the people responsible once when a ticket passes its first-response or "
        "resolution target.",
        "service_levels.jobs.notice_breaches",
    ),
    Job(
        "ticket_rule_timers",
        "Timed ticket rules",
        "Checks rules for passed service targets and time in a status or without an assignee.",
        "routing.timers.ticket_rule_timers",
    ),
    Job(
        "approval_reminders",
        "Approval reminders",
        "Reminds approvers and tells supervisors once about a late decision.",
        "approvals.reminders.notice_reminders",
    ),
    Job(
        "generate_checklists",
        "Generate checklist runs",
        "Creates dated runs for active checklist schedules. Does nothing while Checklists is off.",
        "checklists.schedule.generate_runs",
    ),
    Job(
        "due_reminders",
        "Due reminders",
        "Reminds staff of dated work and tells one supervisor when it is overdue. "
        "Off until the laboratory sets both intervals.",
        "due.reminders.notice_reminders",
    ),
    Job(
        "count_trends",
        "Count trends",
        "Counts each trend rule of the nonconformance module and records the trends reached. "
        "Does nothing while the module is off.",
        "nonconformance.trends.count_trends",
    ),
    Job(
        "queue_client_notices",
        "Queue client notices",
        "Records email notices for client notices that have come into effect.",
        "client_notices.delivery.queue_client_notices",
    ),
    Job(
        "standing_pickups",
        "Standing pickups",
        "Opens a ticket for each scheduled pickup and alerts staff to missed service windows.",
        "pickups.jobs.run_pickups",
    ),
    Job(
        "poll_ticket_mail",
        "Poll ticket mailbox",
        "Checks the dedicated inbox for ticket email when mailbox polling is enabled.",
        "ticket_mail.polling.run",
    ),
    Job(
        "send_notices",
        "Send email notices",
        "Sends email notices that are waiting and retries those that could not be sent.",
        "jobs.outbox.deliver_due",
    ),
    Job(
        "send_webhooks",
        "Send webhooks",
        "Sends and retries notices for connected systems with an active webhook subscription.",
        "webhooks.dispatch.deliver_due",
    ),
    Job(
        "remove_snapshots",
        "Remove expired snapshots",
        "Removes expired ticket link values sent by connected systems. The links remain.",
        "inbound.snapshots.remove_snapshots",
    ),
    Job(
        "remove_kept_typing",
        "Remove kept typing",
        "Removes what people were typing when a session limit signed them out, 24 hours after "
        "the sign-out.",
        "accounts.kept.remove_expired",
    ),
    Job(
        "scan_attachments",
        "Scan attachments",
        "Checks held uploads with the configured local scanner, including earlier files.",
        "attachments.scan_job.run",
    ),
    Job(
        "check_signatures",
        "Check signature integrity",
        "Checks stored signatures and historical review checksums, including in disabled modules.",
        "core.signature_integrity.scheduled_check",
    ),
    Job(
        AUDIT_SEAL_JOB_NAME,
        "Seal audit records",
        "Verifies existing seals and seals newly recorded history.",
        "jobs.audit_seals.seal_records",
    ),
)
JOBS_BY_NAME = {job.name: job for job in JOBS}

# topic -> dotted path of `prepare(notice) -> outbox.Prepared | None` (None: no longer applies).
NOTICE_TOPICS = {
    "ticket_mail.reply": "ticket_mail.outbound.prepare",
    "desk.request": "desk.notifications.prepare_request_notice",
    "desk.breach": "desk.notifications.prepare_breach_notice",
    "pickups.missed": "pickups.escalation.prepare_notice",
    "routing.rule": "routing.notices.prepare",
    "client_notices.available": "client_notices.delivery.prepare",
    "due.work": "due.reminders.prepare",
    "approvals.decision": "approvals.notices.prepare",
    "ticket_tasks.assignment": "ticket_tasks.hooks.prepare",
    "accounts.security": "accounts.security_notices.prepare_security_notice",
    "desk.emergency": "desk.emergency.prepare_emergency_notice",
    "nonconformance.trend": "nonconformance.trends.prepare_trend_notice",
    "nonconformance.recurrence": "nonconformance.recurrence.prepare_recurrence_notice",
}


def notice_handler(topic):
    return import_string(NOTICE_TOPICS[topic])
