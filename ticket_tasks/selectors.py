"""Only current membership grants work. A task never widens restricted access."""

from django.db.models import BooleanField, Case, OuterRef, Q, Value, When
from django.utils import timezone

from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES
from desk.local_days import local_day
from desk.permissions import is_supervisor
from desk.selectors import patient_grant, staff_requests
from jobs.actor import is_system_account
from region_access.scope import ticket_recipients
from teams.models import TeamMembership

from .models import Task


def members(team_id, *, ticket=None):
    people = human_accounts(
        User.objects.filter(
            is_active=True,
            client=None,
            groups__name__in=ROLES,
            team_memberships__team_id=team_id,
            team_memberships__team__is_active=True,
        ).distinct()
    )
    if ticket and ticket.category.is_restricted:
        people = people.filter(ticket_recipients(ticket)).filter(
            Q(groups__name__in=["admin", "supervisor"])
            | Q(team_memberships__team_id=ticket.team_id)
        )
        if ticket.category.preset == "privacy":
            people = people.filter(patient_grant(OuterRef("pk")))
    return people


def active_memberships(user):
    accounts = human_accounts(
        User.objects.filter(pk=user.pk, is_active=True, client=None, groups__name__in=ROLES)
    )
    return TeamMembership.objects.filter(user__in=accounts, team__is_active=True)


def _held(user):
    return (Q(assignee=None) | Q(assignee_id=user.pk)) & Q(
        outcome="", team_id__in=active_memberships(user).values("team_id")
    )


def assigned(user):
    """Ticket ids for the temporary work access predicate, before ticket scoping."""
    return Task.objects.filter(_held(user)).values_list("ticket_id", flat=True)


def can_add(user, ticket):
    """For a workable ticket. A temporary assignment never grants this action."""
    return (
        not is_system_account(user)
        and (
            ticket.assignee_id == user.pk
            or is_supervisor(user)
            or ticket.team.memberships.filter(user=user, team__is_active=True).exists()
        )
        and staff_requests(user).filter(pk=ticket.pk).exists()
    )


def can_finish(user, ticket, task):
    """After work_tickets, require ordinary access or this exact assignment."""
    member = active_memberships(user).filter(team_id=task.team_id).exists()
    if member and task.assignee_id in (None, user.pk):
        return True
    return (member or (is_supervisor(user) and not is_system_account(user))) and (
        staff_requests(user).filter(pk=ticket.pk).exists()
    )


def _late(now):
    day = local_day(Value(now or timezone.now()), prefix="ticket__")
    return Q(outcome="", due_date__lt=day)


def overdue(qs, *, now=None):
    return qs.filter(_late(now))


def visible(user, *, now=None):
    from approvals.selectors import work_tickets

    return (
        Task.objects.filter(ticket__in=work_tickets(user))
        .filter(Q(ticket__in=staff_requests(user)) | _held(user))
        .annotate(
            is_overdue=Case(When(_late(now), then=True), default=False, output_field=BooleanField())
        )
        .select_related("team", "assignee", "ticket")
        .order_by("-is_overdue", "due_date", "pk")
    )


def mine(user, *, now=None):
    return visible(user, now=now).filter(_held(user), assignee_id=user.pk)


def for_team(user, team, *, now=None):
    return visible(user, now=now).filter(outcome="", team=team)
