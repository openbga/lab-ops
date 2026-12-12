"""Content-free requests and reminders addressed to the current staff undertaking a decision."""

from django.db.models import OuterRef
from django.utils import timezone

from accounts.acting import try_hold_access
from accounts.directory import human_accounts
from accounts.models import User
from desk import notifications
from desk.selectors import patient_grant
from jobs import outbox
from jobs.locks import share_lock
from teams.models import Team

from .eligibility import approvers
from .runtime_models import Attempt, State

TOPIC = "approvals.decision"


def _supervisors(ticket):
    from region_access.scope import ticket_recipients

    supervisors = human_accounts(
        User.objects.filter(
            ticket_recipients(ticket),
            is_active=True,
            client_id=None,
            groups__name__in=("admin", "supervisor"),
        ).distinct()
    )
    if ticket.category.preset == "privacy":
        supervisors = supervisors.filter(patient_grant(OuterRef("pk")))
    return supervisors


def _recipients(ticket, attempt, event):
    return _supervisors(ticket) if event == "approval_overdue" else approvers(attempt)


def queue(ticket, attempt, event):
    """For scheduled work, defer the occurrence if a recipient's access is changing."""
    recipients = _recipients(ticket, attempt, event).exclude(email="").order_by("pk")
    if event != "approval_asked":
        ids = list(recipients.values_list("pk", flat=True))
        if not try_hold_access(ids) or not notifications.try_hold_notice_settings(ids):
            return None
        share_lock(User, ids, nowait=True, mode="key share")
        recipients = recipients.filter(pk__in=ids)
    rows = [
        outbox.record(
            recipient=user,
            topic=TOPIC,
            object_id=ticket.pk,
            reference=ticket.number,
            events=[event],
            data={"attempt": attempt.pk},
        )
        for user in recipients
        if notifications.wants_notices(user)
    ]
    if event == "approval_asked":
        outbox.send_after_commit([row.pk for row in rows])
    return len(rows)


def prepare(notice):
    ticket, user, roles = notifications.hold_ticket_notice(notice, "staff")
    if not ticket or not roles or not user.email or not notifications.wants_notices(user):
        return None
    attempt = Attempt.objects.filter(
        pk=notice.data["attempt"], ticket=ticket, current__state=State.WAITING
    ).first()
    if not attempt:
        return None
    if attempt.team_id:
        share_lock(Team, [attempt.team_id], nowait=True)
    event = notice.events[0]
    if event == "approval_overdue" and (not attempt.due_at or attempt.due_at >= timezone.now()):
        return None
    if not _recipients(ticket, attempt, event).filter(pk=user.pk).exists():
        return None
    return notifications.prepared(
        user=user, number=ticket.number, request_id=ticket.pk, event=event, portal=False
    )
