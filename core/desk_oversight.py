"""The supervisor's and team lead's dashboard. Aggregate all teams together, including
teams with no work. A selected team narrows only the member table, never the other figures."""

import logging
from dataclasses import replace
from datetime import timedelta

from django.db.models import Count, Q
from django.urls import reverse
from django.utils.text import slugify

from accounts.roles import ROLES
from desk.date_filters import between_dates
from desk.local_days import age_days
from teams.models import Team

from . import dashboards

logger = logging.getLogger(__name__)

OPEN = {"view": "all", "oversight": "yes", "status": "active"}
MEMBER_LINK_HELP = "Select a team name to see its members."
WORK = (
    ("open", "Open", {}),
    ("unassigned", "Unassigned", {"assignee": "none"}),
    ("overdue", "Overdue", {"clock": "overdue"}),
    ("soon", "Due soon", {"clock": "due_soon"}),
    ("waiting", "Waiting for our answer", {"answer": "waiting"}),
)
MEMBERS = (WORK[0], WORK[2])
AGES = (
    ("new", "0 to 1 day", 0, 1),
    ("recent", "2 to 7 days", 2, 7),
    ("older", "8 to 30 days", 8, 30),
    ("oldest", "Over 30 days", 31, None),
)


def report_readers(user, roles):
    """For menu visibility only. Reports re-evaluate the reader and every ticket."""
    from accounts.directory import human_accounts
    from accounts.models import User

    if not roles.intersection(ROLES):
        return User.objects.none()
    readers = human_accounts(User.objects.filter(pk=user.pk, is_active=True, client=None))
    if "supervisor" not in roles:
        readers = readers.filter(team_memberships__is_lead=True)
    return readers


def _undecided(reading):
    minimum = reading.settings.complaint_days + 1
    cutoff = (
        {"age_min": minimum}
        if reading.multiple_labs
        else {"created_to": (reading.today - timedelta(days=minimum)).isoformat()}
    )
    return {
        "view": "all",
        "oversight": "yes",
        "unrestricted": "yes",
        "complaint": "undecided",
        **cutoff,
    }


def board():
    review = dashboards.COMPLAINTS_REVIEW
    return dashboards.Dashboard(
        key="desk-oversight",
        title="Desk oversight",
        lands_for=("supervisor",),
        audience=lambda r: (
            "supervisor" in r.roles or (r.roles.intersection(ROLES) and r.lead_team_ids)
        ),
        sections=(
            dashboards.Section(
                "work",
                "Complaints",
                (
                    replace(
                        review,
                        params=lambda r: {**review.params(r), "unrestricted": "yes"},
                        definition=lambda r: (
                            review.definition(r) + " Restricted categories are excluded."
                        ),
                    ),
                    dashboards.Row(
                        key="complaints-over-age",
                        label="Complaints still awaiting a decision",
                        area="desk",
                        route="desk:request-list",
                        query=dashboards._tickets,
                        params=_undecided,
                        definition=lambda r: (
                            "Complaints in the teams you oversee that have gone more than "
                            f"{dashboards._days(r.settings.complaint_days)} since logging without "
                            "a decision on whether to investigate. Count whole laboratory days. "
                            "Exclude closed complaints and restricted categories."
                        ),
                        icon="exclamation-triangle",
                        tone="warning",
                        oldest=lambda r: "created_at",
                        oldest_label="Oldest logged",
                        note=lambda r: f"More than {dashboards._days(r.settings.complaint_days)}",
                    ),
                ),
            ),
        ),
        empty="No complaints need attention here.",
        template="core/desk_oversight.html",
        details=details,
    )


def _grouped(tickets, field, filters):
    """One query across every group. An absent group will display zero in each column."""
    counts = {key: Count("pk", filter=condition) for key, condition in filters.items()}
    rows = tickets.order_by().values(field).annotate(**counts)
    return {row[field]: row for row in rows}


def _table(title, first_column, columns, people, counts):
    rows = []
    for pk, label, link, params, laboratory in people:
        cells = []
        for key, heading, extra in columns:
            value = counts.get(pk, {}).get(key, 0)
            url = dashboards.list_url("desk:request-list", {**OPEN, **params, **extra})
            cells.append({"count": value, "url": url, "heading": heading})
        rows.append({"label": label, "link": link, "cells": cells, "laboratory": laboratory})
    return {
        "title": title,
        "first_column": first_column,
        "headings": [heading for _, heading, _ in columns],
        "rows": rows,
        "footer": f"{MEMBER_LINK_HELP} Open includes waiting tickets."
        if first_column == "Team"
        else "",
    }


def _work(teams, tickets):
    from desk.lists import waiting_for_answer

    counts = _grouped(
        tickets,
        "team_id",
        {
            "open": None,
            "unassigned": Q(assignee__isnull=True),
            "overdue": Q(clock_state="overdue"),
            "soon": Q(clock_state="due_soon"),
            "waiting": Q(pk__in=waiting_for_answer(tickets).order_by().values("pk")),
        },
    )
    return _table("Open tickets by team", "Team", WORK, teams, counts)


def _ages(teams, tickets, reading):
    columns = []
    conditions = {}
    if reading.multiple_labs:
        tickets = tickets.alias(ticket_age=age_days("created_at", reading.now))
    for key, heading, youngest, oldest in AGES:
        if reading.multiple_labs:
            params = {"age_min": youngest}
            conditions[key] = Q(ticket_age__gte=youngest)
            if oldest is not None:
                params["age_max"] = oldest
                conditions[key] &= Q(ticket_age__lte=oldest)
        else:
            end = reading.today - timedelta(days=youngest)
            start = reading.today - timedelta(days=oldest) if oldest is not None else None
            params = {"created_to": end.isoformat()}
            if start is not None:
                params["created_from"] = start.isoformat()
            conditions[key] = between_dates("created_at", start, end)
        columns.append((key, heading, params))
    counts = _grouped(tickets, "team_id", conditions)
    return _table("Open tickets by age", "Team", columns, teams, counts)


def _overdue_work(teams, reading):
    from approvals import work
    from ticket_tasks import selectors

    team_ids = [pk for pk, *_ in teams]
    approvals = work.overdue(work.for_team(reading.user), reading.now).filter(
        ticket__team_id__in=team_ids
    )
    tasks = selectors.visible(reading.user, now=reading.now).filter(
        team_id__in=team_ids, outcome=""
    )
    tasks = selectors.overdue(tasks, now=reading.now)
    overdue_approvals = _grouped(approvals, "ticket__team_id", {"count": None})
    overdue_tasks = _grouped(tasks, "team_id", {"count": None})
    headings = ["Overdue approvals", "Overdue tasks"]
    rows = [
        {
            "label": label,
            "link": link,
            "laboratory": laboratory,
            "cells": [
                {
                    "count": overdue_approvals.get(pk, {}).get("count", 0),
                    "url": dashboards.list_url("approvals:todo", {"team": pk, "overdue": "1"}),
                    "heading": headings[0],
                },
                {
                    "count": overdue_tasks.get(pk, {}).get("count", 0),
                    "url": reverse("ticket_tasks:team", args=[pk], query={"overdue": "1"}),
                    "heading": headings[1],
                },
            ],
        }
        for pk, label, link, _, laboratory in teams
    ]
    return {
        "title": "Overdue approvals and tasks by team",
        "first_column": "Team",
        "headings": headings,
        "rows": rows,
        "footer": MEMBER_LINK_HELP,
    }


def _members(team, tickets):
    if team is None:
        return None
    # The ticket list's Person filter accepts active staff accounts only.
    members = (
        team.memberships.filter(user__is_active=True, user__client__isnull=True)
        .select_related("user")
        .order_by("user__first_name", "user__last_name", "user__username")
    )
    rows = [
        (
            m.user_id,
            m.user.get_full_name() or m.user.username,
            "",
            {"team": team.pk, "person": m.user_id},
            "",
        )
        for m in members
    ]
    counts = _grouped(
        tickets.filter(team=team, assignee__isnull=False),
        "assignee_id",
        {"open": None, "overdue": Q(clock_state="overdue")},
    )
    return _table(f"Members of {team.name}", "Member", MEMBERS, rows, counts)


def _count(key, function, *args):
    try:
        with dashboards._on_its_own():
            return function(*args)
    except Exception as exc:
        logger.warning("Dashboard table %s could not be counted (%s)", key, type(exc).__name__)
        return None


def details(reading, params):
    from desk.lists import ACTIVE
    from desk.performance import performance
    from desk.selectors import staff_requests
    from service_levels.selectors import annotate_clock_state

    tickets = staff_requests(reading.user, roles=reading.roles)
    teams = Team.objects.all()
    if "supervisor" not in reading.roles:
        teams = teams.filter(pk__in=reading.lead_team_ids)
        tickets = tickets.filter(team_id__in=reading.lead_team_ids)
    if reading.multiple_labs:
        teams = teams.select_related("laboratory").order_by("laboratory__name", "name", "pk")
    teams = list(teams)
    rows = [
        (
            team.pk,
            team.name,
            dashboards.list_url(
                "dashboard",
                {"dashboard": "desk-oversight", "team": team.pk},
                fragment="member-work",
            ),
            {"team": team.pk},
            team.laboratory.name if reading.multiple_labs else "",
        )
        for team in teams
    ]
    # Resolve the selection solely among visible teams. An unknown team never widens scope.
    selected = next((t for t in teams if str(t.pk) == params.get("team")), None)
    if "team" not in params and teams:
        selected = teams[0]
    active = annotate_clock_state(tickets.filter(status__in=ACTIVE), reading.now)
    show_overdue_work = dashboards.human_staff(reading)
    tables = {
        "work": _count("work", _work, rows, active),
        "ages": _count("ages", _ages, rows, active, reading),
        "show_overdue_work": show_overdue_work,
        "overdue_work": _count("overdue-work", _overdue_work, rows, reading)
        if show_overdue_work
        else None,
        "selected": selected,
        "members": _count("members", _members, selected, active),
        "performance": performance(tickets, reading.now),
    }
    # Offer only destinations that rendered a heading in this reading.
    panels = [tables[key] for key in ("work", "ages", "overdue_work", "members")]
    tables["toc"] = [
        (f"{slugify(panel['title'])}-heading", panel["title"])
        for panel in (*panels, *tables["performance"])
        if panel
    ]
    return tables
