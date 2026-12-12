"""Ticket work and setup panels, also used in the desk's split view."""

from django import template
from django.db.models import Exists, OuterRef

from desk.permissions import is_supervisor
from desk.selectors import staff_requests
from desk.services import ENTRY_STATUSES
from request_forms.services import require_setup
from ticket_tasks import selectors

register = template.Library()


@register.simple_tag
def ticket_work(user, ticket, supervisor, member):
    if hasattr(ticket, "has_tasks"):
        # The desk already checked normal versus temporary access in this reading.
        supervise = supervisor and not ticket.work_only
        can_add = (
            ticket.status in ENTRY_STATUSES
            and not ticket.work_only
            and (supervise or (member and ticket.team.is_active) or ticket.assignee_id == user.pk)
        )
        if not ticket.has_tasks:
            return {"can_add": True, "tasks": []} if can_add else None
    else:
        can_add = ticket.status in ENTRY_STATUSES and selectors.can_add(user, ticket)
        supervise = is_supervisor(user) and staff_requests(user).filter(pk=ticket.pk).exists()
    eligible = selectors.members(OuterRef("team_id"), ticket=ticket)
    tasks = list(
        selectors.visible(user)
        .filter(ticket=ticket)
        .select_related("plan", "created_by", "finished_by")
        .annotate(
            available=Exists(eligible),
            named_available=Exists(eligible.filter(pk=OuterRef("assignee_id"))),
            member=Exists(selectors.active_memberships(user).filter(team_id=OuterRef("team_id"))),
        )
        .order_by("outcome", "-is_overdue", "due_date", "pk")
    )
    if not tasks and not can_add:
        return None
    # Without normal access visible() has already limited this panel to the
    # reader's own unfinished work. No other team's or person's task appears.
    for task in tasks:
        task.may_finish = not task.outcome and (task.member or supervise)
        task.rerouted = task.plan_id and (
            task.assignee_id != task.plan.assignee_id
            or task.plan.team_id not in (None, task.team_id)
        )
    return {"tasks": tasks, "can_add": can_add}


@register.simple_tag
def form_tasks(user, template):
    require_setup(user)
    return template.task_recipes.select_related("team", "assignee")
