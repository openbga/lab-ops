"""A task assignment only reaches the named person while the work is theirs."""

from desk import notifications
from jobs import outbox
from jobs.locks import share_lock
from teams.models import Team

from .models import Task
from .selectors import members

TOPIC = "ticket_tasks.assignment"
EVENT = "task_assigned"


def assigned(ticket, task):
    user = task.assignee
    if not user or not user.email or not notifications.wants_notices(user):
        return
    row = outbox.record(
        recipient=user,
        topic=TOPIC,
        object_id=ticket.pk,
        reference=ticket.number,
        events=[EVENT],
        data={"task": task.pk},
    )
    outbox.send_after_commit([row.pk])


def prepare(notice):
    ticket, user, roles = notifications.hold_ticket_notice(notice, "staff")
    if not ticket or not roles or not user.email or not notifications.wants_notices(user):
        return None
    task = Task.objects.filter(
        pk=notice.data["task"], ticket=ticket, assignee=user, outcome=""
    ).first()
    if not task:
        return None
    share_lock(Team, [task.team_id], nowait=True)
    if not members(task.team_id, ticket=ticket).filter(pk=user.pk).exists():
        return None
    return notifications.prepared(
        user=user, number=ticket.number, request_id=ticket.pk, event=EVENT, portal=False
    )
