"""Content-free requests and reminders addressed to the current approvers."""

from django.db.models import OuterRef
from django.utils import timezone

from accounts.acting import try_hold_access
from accounts.directory import human_accounts
from accounts.models import User
from clients.approvers import eligible_approvers
from clients.models import Client, ClientSite
from desk import notifications
from desk.selectors import patient_grant
from jobs import outbox
from jobs.locks import share_lock
from request_forms.models import TemplateField
from teams.models import Team

from .eligibility import WORKABLE, approvers, visible_answers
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


def _portal_decision(attempt, event):
    # Overdue decisions are escalated to staff, whoever was asked to decide.
    return event != "approval_overdue" and attempt.slot.client_approval


def _recipients(ticket, attempt, event):
    if event == "approval_overdue":
        return _supervisors(ticket)
    if not attempt.slot.client_approval:
        return approvers(attempt)
    field_id = attempt.slot.amount_field_id
    if field_id and not visible_answers(ticket.pk, field_id).filter(superseded_at=None).exists():
        return User.objects.none()
    return eligible_approvers(ticket)


def queue(ticket, attempt, event):
    """For scheduled work, defer the occurrence if a recipient's access is changing."""
    recipients = _recipients(ticket, attempt, event).exclude(email="").order_by("pk")
    if event != "approval_asked":
        ids = list(recipients.values_list("pk", flat=True))
        if not try_hold_access(ids) or not notifications.try_hold_notice_settings(ids):
            return None
        share_lock(User, ids, nowait=True, mode="key share")
        recipients = recipients.filter(pk__in=ids)
    data = {"attempt": attempt.pk}
    if _portal_decision(attempt, event):
        data["portal"] = True
        data["client"] = ticket.client_id
    rows = [
        outbox.record(
            recipient=user,
            topic=TOPIC,
            object_id=ticket.pk,
            reference=ticket.number,
            events=[event],
            data=data,
        )
        for user in recipients
        if notifications.wants_notices(user)
    ]
    if event == "approval_asked":
        outbox.send_after_commit([row.pk for row in rows])
    return len(rows)


def prepare(notice):
    portal = notice.data.get("portal") is True
    ticket, user, roles = notifications.hold_ticket_notice(notice, "portal" if portal else "staff")
    if not ticket or ticket.status not in WORKABLE or not user.email:
        return None
    if not notifications.wants_notices(user) or (not portal and not roles):
        return None
    attempt = (
        Attempt.objects.select_related("slot")
        .filter(pk=notice.data["attempt"], ticket=ticket, current__state=State.WAITING)
        .first()
    )
    if not attempt:
        return None
    if attempt.team_id:
        share_lock(Team, [attempt.team_id], nowait=True)
    event = notice.events[0]
    if portal != _portal_decision(attempt, event):
        return None
    if portal:
        # hold_ticket_notice has already held the ticket, account, access grant and
        # category. Cover the site's activity, the self-approval rule and field visibility too.
        if not ticket.client_id or ticket.client_id != notice.data.get("client"):
            return None
        share_lock(Client, [ticket.client_id], nowait=True)
        share_lock(ClientSite, [ticket.site_id], nowait=True)
        share_lock(TemplateField, [attempt.slot.amount_field_id], nowait=True)
    if event == "approval_overdue" and (not attempt.due_at or attempt.due_at >= timezone.now()):
        return None
    if not _recipients(ticket, attempt, event).filter(pk=user.pk).exists():
        return None
    return notifications.prepared(
        user=user, number=ticket.number, request_id=ticket.pk, event=event, portal=portal
    )
