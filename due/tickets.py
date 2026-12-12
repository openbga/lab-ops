"""Dated work within the desk's existing queues and privacy request scope."""

from django.db.models import Q, Value
from django.db.models.functions import TruncDate
from django.urls import reverse
from django.utils import timezone

from approvals import work
from desk.local_days import local_day
from desk.selectors import staff_requests
from privacy.permissions import CAPABILITY
from privacy.selectors import requests as privacy_requests
from ticket_tasks import selectors as tasks

from .common import Source


def sources(scope):
    user = scope.user
    if scope.team or scope.supervising:
        decisions = work.for_team(user, scope.team)
    else:
        decisions = work.todo(user)
    yield Source(
        key="approval",
        label="Approval decision",
        rows=decisions,
        day=TruncDate("due_at", tzinfo=timezone.get_default_timezone()),
        instant="due_at",
        late=Q(due_at__lt=scope.now),
        native_reminders=True,
        target="ticket_id",
        reference="ticket__number",
        url=lambda obj, target: (
            reverse("desk:request-detail", args=[target]) + "#approvals-heading"
        ),
    )

    if scope.team:
        pending = tasks.for_team(user, scope.team, now=scope.now)
    elif scope.supervising:
        # Temporary work access alone does not confer oversight of a ticket.
        pending = tasks.visible(user, now=scope.now).filter(
            outcome="", ticket__in=staff_requests(user, scope.roles)
        )
    else:
        pending = tasks.mine(user, now=scope.now)
    yield Source(
        key="ticket-task",
        label="Ticket task",
        rows=pending,
        day="due_date",
        today=local_day(Value(scope.now), prefix="ticket__"),
        late=Q(is_overdue=True),
        target="ticket_id",
        reference="ticket__number",
        url=lambda obj, target: reverse("desk:request-detail", args=[target]) + f"#task-{obj}",
    )

    if scope.modules.get("privacy") and CAPABILITY in scope.capabilities:
        # The deadline still applies between the decision and notification.
        requests = privacy_requests(user).filter(notified_on=None)
        if scope.team:
            requests = requests.filter(ticket__team=scope.team)
        elif not scope.supervising:
            requests = requests.filter(ticket__assignee=user)
        yield Source(
            key="privacy-request",
            label="Privacy request",
            rows=requests,
            day="due_on",
            identity="ticket_id",
            target="ticket_id",
            reference="ticket__number",
            url=lambda obj, target: reverse("privacy:request-detail", args=[target]),
        )
