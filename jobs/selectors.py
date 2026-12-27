"""Reads for the Scheduled jobs page (administrators): each job's last run, the settings, and the
email notices that need attention. Notices about a ticket name it only to a reader who may open
that ticket (desk.selectors.staff_requests), and notices of a trend reached only while the
nonconformance module is on, to a reader who may read trends."""

from dataclasses import dataclass
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import Http404
from django.utils import timezone

from .models import JobOutcome, JobSettings, JobState, Notice, NoticeStatus
from .registry import JOBS

# A run every few minutes is expected; past this, the page warns that the jobs are not running.
STALE_AFTER = timedelta(minutes=30)
# How far back the page counts sent and unsent notices.
RECENT = timedelta(days=7)
# Most notices the attention table lists.
ATTENTION_LIMIT = 25
# Notice topics whose object is a ticket (desk.models.ServiceRequest).
TICKET_TOPICS = frozenset(
    {
        "ticket_mail.reply",
        "desk.request",
        "desk.breach",
        "pickups.missed",
        "routing.rule",
        "approvals.decision",
        "ticket_tasks.assignment",
    }
)
# Notices of emergency access (desk.emergency): their object is the use, which names a ticket.
EMERGENCY_TOPIC = "desk.emergency"
NEEDS_ATTENTION = Q(status=NoticeStatus.FAILED) | Q(status=NoticeStatus.WAITING, attempts__gt=0)


def current_settings():
    """The settings row, or an unsaved one with the defaults (never created by reading)."""
    return JobSettings.objects.filter(pk=1).first() or JobSettings()


@dataclass
class JobRow:
    job: object  # jobs.registry.Job
    state: JobState | None

    @property
    def never_run(self):
        return self.state is None or self.state.last_started_at is None

    @property
    def failed(self):
        return self.state is not None and self.state.last_outcome == JobOutcome.FAILED


def job_rows():
    states = {state.name: state for state in JobState.objects.all()}
    return [JobRow(job, states.get(job.name)) for job in JOBS]


def scheduler_status(rows, now=None):
    """The scheduler's state and the latest start time: "never" when no job has started,
    "stale" when the latest start is older than STALE_AFTER, else "running"."""
    now = now or timezone.now()
    starts = [row.state.last_started_at for row in rows if not row.never_run]
    if not starts:
        return "never", None
    latest = max(starts)
    return ("stale" if now - latest > STALE_AFTER else "running"), latest


def _notices(viewer):
    """Apply scope before counting or taking the first page, including notices whose object
    is an emergency access record. Client notices require full notice management access."""
    from client_notices.delivery import TOPIC as CLIENT_NOTICE_TOPIC
    from client_notices.selectors import staff_notices
    from desk.models import EmergencyAccess
    from desk.selectors import staff_requests, ticket_limits_off
    from nonconformance import trends

    tickets = staff_requests(viewer)
    visible_trends = trends.visible_trends(tickets).values("pk")
    uses = EmergencyAccess.objects.filter(ticket_id__in=tickets)
    return Notice.objects.filter(
        ticket_limits_off()
        | ~Q(topic__in=(*TICKET_TOPICS, EMERGENCY_TOPIC, trends.TOPIC))
        | Q(topic=trends.TOPIC, object_id__in=visible_trends)
        | Q(topic__in=TICKET_TOPICS, object_id__in=tickets)
        | Q(topic=EMERGENCY_TOPIC, object_id__in=uses.values("pk"))
    ).filter(~Q(topic=CLIENT_NOTICE_TOPIC) | Q(object_id__in=staff_notices(viewer)))


def notice_counts(viewer, now=None):
    """Waiting and failed notices, and sent and not sent in the last RECENT."""
    since = (now or timezone.now()) - RECENT
    # Limit the rows before aggregating so the status/created_at index can skip old outcomes.
    outstanding = Q(status__in=(NoticeStatus.WAITING, NoticeStatus.FAILED))
    recent = Q(status__in=(NoticeStatus.SENT, NoticeStatus.NOT_SENT), created_at__gte=since)
    return (
        _notices(viewer)
        .filter(outstanding | recent)
        .aggregate(
            attention=Count("pk", filter=NEEDS_ATTENTION),
            waiting=Count("pk", filter=Q(status=NoticeStatus.WAITING)),
            retrying=Count("pk", filter=Q(status=NoticeStatus.WAITING, attempts__gt=0)),
            failed=Count("pk", filter=Q(status=NoticeStatus.FAILED)),
            sent=Count("pk", filter=Q(status=NoticeStatus.SENT)),
            not_sent=Count("pk", filter=Q(status=NoticeStatus.NOT_SENT)),
        )
    )


def attention_count(viewer):
    """All notices needing attention, including those beyond the overview's first 25."""
    return _notices(viewer).filter(NEEDS_ATTENTION).count()


def notices_needing_attention(viewer):
    """Failed notices and those waiting to be retried, newest first, at most ATTENTION_LIMIT.
    Each gets `.ticket_id` (the ticket's id when `viewer` may open it, else None), so the page
    names a ticket, and who the notice was for, only to someone who may read the ticket;
    `.trend_id` (a trend reached, nonconformance.trends, while its module is on and `viewer` may
    read trends, else None); and `.capa_id` (the CAPA of a possible recurrence,
    nonconformance.recurrence, on the same terms)."""
    from core.modules import is_enabled
    from desk.models import EmergencyAccess
    from desk.selectors import staff_requests
    from nonconformance import recurrence, trends

    notices = list(
        _notices(viewer)
        .filter(NEEDS_ATTENTION)
        .select_related("recipient")
        .order_by("-created_at", "-pk")[:ATTENTION_LIMIT]
    )
    # A notice of emergency access names the use, which names its ticket (desk.emergency).
    uses = {n.object_id for n in notices if n.topic == EMERGENCY_TOPIC}
    use_tickets = dict(EmergencyAccess.objects.filter(pk__in=uses).values_list("pk", "ticket_id"))

    def ticket_of(notice):
        if notice.topic in TICKET_TOPICS:
            return notice.object_id
        return use_tickets.get(notice.object_id) if notice.topic == EMERGENCY_TOPIC else None

    ticket_ids = {ticket_of(n) for n in notices} - {None}
    readable = set(staff_requests(viewer).filter(pk__in=ticket_ids).values_list("pk", flat=True))
    trend_ids = {n.object_id for n in notices if n.topic == trends.TOPIC}
    readable_trends = set()
    if trend_ids and is_enabled(trends.MODULE):
        try:
            readable_trends = set(
                trends.staff_trends(viewer).filter(pk__in=trend_ids).values_list("pk", flat=True)
            )
        except PermissionDenied, Http404:
            readable_trends = set()
    mark_ids = {n.object_id for n in notices if n.topic == recurrence.TOPIC}
    capas = {}
    if mark_ids and is_enabled(recurrence.MODULE):
        try:
            capas = dict(
                recurrence.staff_marks(viewer)
                .filter(pk__in=mark_ids)
                .values_list("pk", "watch__capa_id")
            )
        except PermissionDenied, Http404:
            capas = {}
    for notice in notices:
        ticket_id = ticket_of(notice)
        notice.ticket_id = ticket_id if ticket_id in readable else None
        trend_id = notice.object_id if notice.topic == trends.TOPIC else None
        notice.trend_id = trend_id if trend_id in readable_trends else None
        notice.capa_id = capas.get(notice.object_id) if notice.topic == recurrence.TOPIC else None
    return notices
