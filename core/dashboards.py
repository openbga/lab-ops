"""The dashboards: pages at the Dashboard's address, one for each kind of work (docs/product.md,
"Dashboards"). A person with more than one sees them as tabs.

Every dashboard is declared once, in DASHBOARDS: who sees it, the optional modules it needs, and
its rows in order, in sections: work first, then what is at risk, then how the work is going
where the person manages it. A supervisor lands on the first dashboard declared for one of
their roles (`lands_for`), everyone else on My work.

Each row names the list it opens: its route and the filters it opens it with. Its figures come
from that list's own query (the list's `*_query` function, which its page passes to
core.lists.list_response) run through core.lists.list_rows with those filters, so it reads
through the same scope helpers (desk.selectors.staff_requests and each module's own) and the
count on the dashboard and on the list agree at the moment of reading. A row's parts (the overdue
part, due soon) narrow the same rows by the condition the list applies for the matching filter;
its count, its parts and its oldest come from one aggregate query.

A row shows only to a person who may open its list (its `audience`) and only while every module
it needs is on, in the request's one reading of the switches. Audiences are decided from the
page's reading alone, never by a query of their own (a fact an audience needs is read into the
Reading, once for the page). A row that counts nothing shows at
zero, with no warning tone. Each row is counted on its own: one that fails says that it could not
be counted, and the rest of the page shows; one whose audience cannot be decided is left out.
The page is counted in one reading (core.concurrency.one_reading) on each visit; nothing on it
is cached. Rows count tickets and quality records and never show form answers, person-level
keys or patient-marked values, so no figure counts or names a patient.
"""

import logging
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Count, F, Min, OuterRef, Q, Subquery
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import SimpleLazyObject

from accounts.roles import ROLES, roles_and_capabilities
from jobs.actor import is_system_account
from locations.timezones import additional_laboratories

from . import dashboard_settings
from .lists import list_rows

logger = logging.getLogger(__name__)

# Area of each row: its group's name and the sidebar family whose colour its stub takes.
AREAS = {
    "desk": ("Service desk", "desk"),
    "setup": ("Setup", "setup"),
    "records_review": ("Access and audit records", "records"),
    "clients": ("Clients", "clients"),
    "nonconformance": ("Quality", "records"),
    "documents": ("Controlled documents", "records"),
    "internal_audits": ("Internal audits", "records"),
    "labeval": ("Lab eVal", "records"),
}
STATUS = {
    "hold": "Needs a decision",
    "info": "Waiting",
    "progress": "In review",
    "warning": "Needs attention",
    "danger": "Overdue",
}
NOT_COUNTED = "Could not be counted"


@dataclass(frozen=True)
class Reading:
    """What one page of a dashboard is counted from, read once: the account as it stands in the
    page's reading, its roles and whether it is an automated account, the switches of the optional
    modules, the moment and the laboratory's day of the count, and the dashboards' settings."""

    user: object
    roles: frozenset
    capabilities: frozenset
    lead_team_ids: frozenset
    owns_clients: bool
    modules: dict
    now: object
    today: object
    settings: object
    multiple_labs: bool = False
    is_system: bool = False


@dataclass(frozen=True)
class Part:
    """A part of a row's figure: its rows narrowed by `condition(reading)` (a Q over the list's
    query). `params`, where the list has a matching filter, are the filters added to the row's to
    list exactly these rows."""

    key: str
    label: str | tuple[str, str]
    condition: Callable
    params: dict | None = None
    tone: str = "danger"
    show_zero: bool = False
    count_field: str = "pk"  # Count a related key for, e.g., accounts by client.

    def label_for(self, count):
        if isinstance(self.label, tuple):
            return self.label[0 if count == 1 else 1]
        return self.label


@dataclass(frozen=True)
class Row:
    """One row of a dashboard: a count of the rows the list at `route`, opened with `params`,
    shows, with its parts and the age of its oldest, and a link to that list."""

    key: str
    label: str
    area: str
    route: str
    params: Callable  # (reading) -> the list's filters
    query: Callable  # (reading) -> the list's query (core.lists.list_rows keyword arguments)
    definition: Callable  # (reading) -> what the row counts, for the definitions sheet
    icon: str
    tone: str
    unit: tuple = ("ticket", "tickets")
    audience: Callable = lambda reading: True  # noqa: E731
    module: str | None = None
    oldest: Callable | None = None  # (reading) -> the expression the oldest is the least of
    oldest_label: str = "Oldest"
    past_due: bool = False
    fragment: str = ""
    link_parts: bool = False
    parts: tuple = ()
    status: str = ""
    note: Callable | None = None  # (reading) -> a short line shown under the label

    def shown_to(self, reading):
        return (self.module is None or reading.modules.get(self.module, False)) and bool(
            self.audience(reading)
        )


@dataclass(frozen=True)
class Section:
    key: str  # "work", "risk" or "progress"
    title: str
    rows: tuple


@dataclass(frozen=True)
class Dashboard:
    key: str
    title: str
    sections: tuple
    audience: Callable = lambda reading: True  # noqa: E731
    modules: tuple = ()
    lands_for: tuple = ()  # roles that land on this dashboard
    empty: str = "Nothing is waiting for you right now."
    # Tables and measures that summarize more than one list, read only on this dashboard.
    details: Callable | None = None  # (reading, request.GET) -> template data
    template: str | None = None
    offer_new_client: bool = False

    def shown_to(self, reading):
        return all(reading.modules.get(key, False) for key in self.modules) and bool(
            self.audience(reading)
        )

    def rows(self):
        return [row for section in self.sections for row in section.rows]


@dataclass
class Counted:
    """A row as counted for one page."""

    row: Row
    url: str
    params: dict
    count: int | None = None
    oldest_at: object = None
    days_past_due: int = 0
    oldest_age: str = ""
    parts: list = field(default_factory=list)
    definition: str = ""
    note: str = ""

    def __getitem__(self, name):
        """A counted row also reads as a mapping (row["count"], row["url"]), as the dashboard's
        queues did before the dashboards were declared."""
        try:
            return getattr(self, name)
        except AttributeError:
            raise KeyError(name) from None

    @property
    def failed(self):
        return self.count is None

    @property
    def label(self):
        return self.row.label

    @property
    def area(self):
        return self.row.area

    @property
    def tone(self):
        return self.row.tone if self.count else "neutral"

    @property
    def status(self):
        return NOT_COUNTED if self.failed else (self.row.status or STATUS[self.row.tone])

    @property
    def unit(self):
        return self.row.unit[0] if self.count == 1 else self.row.unit[1]

    @property
    def oldest_is_date(self):
        return self.oldest_at is not None and not hasattr(self.oldest_at, "hour")

    @property
    def part_links(self):
        """Filter links beside the main link. A link must never contain another link."""
        return [part for part in self.parts if part["url"]] if self.row.link_parts else []

    @property
    def details(self):
        """What the row's second line says, in order: why it has no count, or its parts that
        count something, the age of its oldest (or its status where it has none) and its note."""
        if self.failed:
            return [{"text": NOT_COUNTED}]
        items = [
            {"part": part}
            for part in self.parts
            if (part["count"] or part["show_zero"]) and not (self.row.link_parts and part["url"])
        ]
        if self.oldest_at is not None:
            items.append({"oldest": True})
            if self.days_past_due > 0:
                items.append({"text": f"{_days(self.days_past_due)} past due"})
        elif self.count:
            items.append({"text": self.status})
        if self.note:
            items.append({"text": self.note})
        return items


# ------------------------------------------------------------------------------ counting


@contextmanager
def _on_its_own():
    """A savepoint for one row inside the page's reading: a row whose query fails is rolled back
    to it, and the reading goes on for the next row."""
    if connection.in_atomic_block:
        with transaction.atomic():
            yield
    else:
        yield


def list_url(route, params, fragment=""):
    return reverse(route, query=params, fragment=fragment or None)


def count_row(row, reading):
    """Count `row` for `reading` with one aggregate query over the rows its list shows. Whatever
    fails, in what the row declares or in its query, leaves the row not counted: it still shows,
    with a link to its list, and the rest of the page is counted."""
    counted = Counted(row=row, url=reverse(row.route), params={})
    try:
        with _on_its_own():
            params = row.params(reading)
            counted.params = params
            counted.url = list_url(row.route, params, row.fragment)
            counted.definition = row.definition(reading)
            counted.note = row.note(reading) if row.note else ""
            totals = {"count": Count("pk", distinct=True)}
            for part in row.parts:
                totals[f"part_{part.key}"] = Count(
                    part.count_field, distinct=True, filter=part.condition(reading)
                )
            rows = list_rows(params, **row.query(reading))
            if row.oldest is not None:
                event = row.oldest(reading)
                totals["oldest"] = Min(event)
                if reading.multiple_labs and row.area == "desk":
                    from desk.local_days import age_days

                    # Use the same event as the oldest timestamp. A later event in another
                    # zone can have crossed more midnights. This subquery is uncorrelated.
                    first = rows.annotate(
                        oldest_event=F(event) if isinstance(event, str) else event,
                        event_age=age_days("oldest_event", reading.now),
                    ).order_by("oldest_event", "pk")
                    totals["age"] = Min(Subquery(first.values("event_age")[:1]))
            figures = rows.aggregate(**totals)
    except Exception as exc:  # each row on its own: the rest of the page still shows
        # The row and the class of the error only: a database message can quote values.
        logger.warning("Dashboard row %s could not be counted (%s)", row.key, type(exc).__name__)
        return counted
    counted.count = figures["count"]
    counted.oldest_at = figures.get("oldest")
    if row.past_due and counted.oldest_is_date:
        counted.days_past_due = (reading.today - counted.oldest_at).days
    if (age := figures.get("age")) is not None:
        counted.oldest_age = f"{_days(age)} ago" if age > 0 else "today"
    counted.parts = [
        {
            "key": part.key,
            "show_zero": part.show_zero,
            "label": part.label_for(figures[f"part_{part.key}"]),
            "count": figures[f"part_{part.key}"],
            "tone": part.tone if figures[f"part_{part.key}"] else "neutral",
            "url": list_url(row.route, {**params, **part.params}, row.fragment)
            if part.params
            else None,
        }
        for part in row.parts
    ]
    return counted


def read(request_user, modules, now=None):
    """The Reading of one dashboard page for this account (as the page's reading holds it)."""
    from region_access.clients import staff_clients

    now = now or timezone.now()
    roles, capabilities = roles_and_capabilities(request_user)
    return Reading(
        user=request_user,
        roles=frozenset(roles),
        capabilities=frozenset(capabilities),
        lead_team_ids=frozenset(
            request_user.team_memberships.filter(is_lead=True)
            .order_by()
            .values_list("team_id", flat=True)
        ),
        owns_clients=staff_clients(request_user, roles=roles)
        .filter(account_owner=request_user, is_active=True)
        .exists(),
        modules=dict(modules),
        now=now,
        today=timezone.localdate(now, timezone.get_default_timezone()),
        settings=dashboard_settings.current(),
        multiple_labs=additional_laboratories().exists(),
        is_system=is_system_account(request_user),
    )


class AudienceQueried(RuntimeError):
    """An audience check tried to read the database."""


def _no_queries(execute, sql, params, many, context):
    raise AudienceQueried("An audience is decided from the page's reading alone.")


def _shown(declared, reading):
    """Whether a dashboard or a row is shown to this reading's account. An audience is decided
    from the reading alone (the account's roles, the modules' switches, whatever read() adds):
    a check that tries to query is refused before its statement is sent, so nothing in it can
    fail in the database and leave the page's reading unusable for the rows after it. One whose
    audience cannot be decided (its check fails) is left out, and the rest of the page shows:
    nobody is shown a row on a guess."""
    try:
        with connection.execute_wrapper(_no_queries):
            return declared.shown_to(reading)
    except Exception as exc:
        # The key and the class of the error only, as for a row that cannot be counted.
        logger.warning(
            "Dashboard audience of %s could not be decided (%s)", declared.key, type(exc).__name__
        )
        return False


def visible(reading):
    """The dashboards this reading's account sees, in declared order."""
    return [board for board in DASHBOARDS if _shown(board, reading)]


def landing(boards, reading):
    """The dashboard the account lands on: the first declared for one of its roles, else the
    first it sees (My work)."""
    for board in boards:
        if reading.roles.intersection(board.lands_for):
            return board
    return boards[0] if boards else None


def board_details(board, reading, params):
    """Keep the work lists usable if the dashboard's additional figures cannot be read."""
    if board.details is None:
        return {}
    try:
        with _on_its_own():
            return board.details(reading, params)
    except Exception as exc:
        logger.warning(
            "Dashboard details %s could not be counted (%s)", board.key, type(exc).__name__
        )
        return None


def draw(board, reading):
    """The board's sections, each with its rows in area groups, counted for `reading`."""
    sections = []
    for section in board.sections:
        counted = [count_row(row, reading) for row in section.rows if _shown(row, reading)]
        if not counted:
            continue
        groups = []
        for row in counted:
            if not groups or groups[-1]["area"] != row.area:
                name, family = AREAS[row.area]
                groups.append({"area": row.area, "name": name, "family": family, "rows": []})
            groups[-1]["rows"].append(row)
        sections.append(
            {"key": section.key, "title": section.title, "groups": groups, "rows": counted}
        )
    return sections


# ------------------------------------------------------------------------------ the lists


def _tickets(reading):
    from desk.lists import list_query

    # The service clocks are read at the moment of the count, the one the page shows.
    return list_query(reading.user, now=reading.now)


def _approvals(reading):
    from approvals.work_views import todo_query

    return todo_query(reading.user, now=reading.now)


def _tasks(reading):
    from ticket_tasks.views import queue_query

    return queue_query(reading.user, now=reading.now)


def human_staff(reading):
    return bool(reading.roles.intersection(ROLES)) and not reading.is_system


def _organizations(reading):
    from clients.views import list_query

    return list_query(reading.user)


def _corrective_actions(reading):
    from nonconformance.views import action_list_query

    return action_list_query(reading.user, reading.today)


def _capa_actions(reading):
    from nonconformance.capa_views import action_list_query

    return action_list_query(reading.user, reading.today)


def _to_read(reading):
    from documents.reading_views import to_read_query

    return to_read_query(reading.user, reading.today)


def _findings(reading):
    from internal_audits.views import finding_list_query

    return finding_list_query(reading.user, reading.today)


def software_reviews(reading):
    from labeval.history_views import review_query

    return review_query(reading.user, reading.today)


def _latest_assignment_to(reading):
    """When each ticket was last assigned to the reader, as its timeline records it (the
    creation or the latest assignment naming them)."""
    from desk.models import EntryKind, RequestEntry

    return Subquery(
        RequestEntry.objects.filter(
            request=OuterRef("pk"),
            kind=EntryKind.EVENT,
            event_action__in=("created", "assigned"),
            event_data__assignee_id=reading.user.pk,
        )
        .order_by("-created_at", "-pk")
        .values("created_at")[:1]
    )


def _client_roles(reading):
    from clients.permissions import MANAGE_ROLES

    return reading.roles.intersection(MANAGE_ROLES)


def _waiting_filter(reading):
    """A relative threshold where the tickets may have different dates for today."""
    days = reading.settings.waiting_on_client_days
    if reading.multiple_labs:
        return {"waiting_over": days}
    return {"waiting_before": (reading.today - timedelta(days=days)).isoformat()}


def _open_capa_action():
    from nonconformance.models import CapaActionState

    return Q(state=CapaActionState.OPEN)


def _days(count):
    return f"{count} day{'' if count == 1 else 's'}"


def _clock(state):
    return lambda reading: Q(clock_state=state)


MY_OPEN = Row(
    key="my-open",
    label="My open tickets",
    area="desk",
    route="desk:request-list",
    params=lambda reading: {"view": "my-open"},
    query=_tickets,
    definition=lambda reading: (
        "Tickets assigned to you that are open or waiting. Overdue: a service clock is past its "
        "due time. Due soon: a service clock is due within its warning time. The oldest is "
        "measured from the latest assignment to you."
    ),
    icon="person-circle",
    tone="info",
    oldest=_latest_assignment_to,
    oldest_label="Oldest assigned to you",
    parts=(
        Part("overdue", "overdue", _clock("overdue"), {"clock": "overdue"}),
        Part("due_soon", "due soon", _clock("due_soon"), {"clock": "due_soon"}, tone="warning"),
    ),
)
TO_DECIDE = Row(
    key="to-decide",
    label="To decide",
    area="desk",
    route="approvals:todo",
    params=lambda reading: {},
    query=_approvals,
    definition=lambda reading: (
        "Waiting approval steps you are eligible to decide. "
        "A step is overdue after its decision deadline."
    ),
    icon="check2",
    tone="hold",
    unit=("approval", "approvals"),
    audience=human_staff,
    parts=(Part("overdue", "overdue", lambda r: Q(due_at__lt=r.now), {"overdue": "1"}),),
    link_parts=True,
)
MY_TASKS = Row(
    key="my-tasks",
    label="My tasks",
    area="desk",
    route="ticket_tasks:mine",
    params=lambda reading: {},
    query=_tasks,
    definition=lambda reading: (
        "Open ticket tasks assigned to you. A task is overdue after its due date in the "
        "ticket's performing laboratory."
    ),
    icon="list-check",
    tone="info",
    unit=("task", "tasks"),
    audience=human_staff,
    status="Open",
    parts=(Part("overdue", "overdue", lambda r: Q(is_overdue=True), {"overdue": "1"}),),
    link_parts=True,
)
WAITING_FOR_ANSWER = Row(
    key="waiting-for-answer",
    label="Waiting for our answer",
    area="desk",
    route="desk:request-list",
    params=lambda reading: {"view": "my-open", "answer": "waiting"},
    query=_tickets,
    definition=lambda reading: (
        "Tickets assigned to you, open or waiting, whose latest client-visible entry is a portal "
        "reply or a logged contact from the client, with no reply or logged contact that reached "
        "the client after it. The oldest is measured from that entry."
    ),
    icon="reply",
    tone="warning",
    oldest=lambda reading: "answer_waiting_since",
    oldest_label="Oldest client entry",
)
UNASSIGNED = Row(
    key="unassigned",
    label="Unassigned in my teams",
    area="desk",
    route="desk:request-list",
    params=lambda reading: {"view": "unassigned"},
    query=_tickets,
    definition=lambda reading: (
        "Open or waiting tickets in your teams with nobody assigned. Take one or assign it. The "
        "oldest is measured from when the ticket was logged."
    ),
    icon="inbox",
    tone="warning",
    oldest=lambda reading: "created_at",
    oldest_label="Oldest logged",
)
COMPLAINTS_UNDECIDED = Row(
    key="complaints-undecided",
    label="My complaints with no decision recorded",
    area="desk",
    route="desk:request-list",
    params=lambda reading: {"view": "all", "assignee": "me", "complaint": "undecided"},
    query=_tickets,
    definition=lambda reading: (
        "Complaints assigned to you, not closed, with no decision recorded on whether to "
        "investigate. The oldest is measured from when the ticket was logged."
    ),
    icon="exclamation-triangle",
    tone="warning",
    status="Needs a decision",
    oldest=lambda reading: "created_at",
    oldest_label="Oldest logged",
)
COMPLAINTS_REVIEW = Row(
    key="complaints-review",
    label="Complaints awaiting my review",
    area="desk",
    route="desk:request-list",
    params=lambda reading: {"view": "complaints-review", "complaint": "review"},
    query=_tickets,
    definition=lambda reading: (
        "Decided complaints you may review independently: you have not been their assignee and "
        "have not recorded or revised their decision. For supervisors."
    ),
    icon="list-check",
    tone="progress",
    audience=lambda reading: "supervisor" in reading.roles,
    oldest=lambda reading: "created_at",
    oldest_label="Oldest logged",
)
WAITING_ON_CLIENT = Row(
    key="waiting-on-client",
    label="Waiting on the client too long",
    area="desk",
    route="desk:request-list",
    params=lambda reading: {
        "view": "my-open",
        "status": "waiting_client",
        **_waiting_filter(reading),
    },
    query=_tickets,
    definition=lambda reading: (
        "Tickets assigned to you that have been waiting on the client for more than "
        f"{_days(reading.settings.waiting_on_client_days)}, counted in whole days from the "
        "latest change to that status. The number of days is the laboratory's setting. The "
        "oldest is measured from that change."
    ),
    icon="clock-history",
    tone="warning",
    oldest=lambda reading: "client_waiting_since",
    oldest_label="Oldest waiting",
    note=lambda reading: f"More than {_days(reading.settings.waiting_on_client_days)}",
)
NO_CONTACT = Row(
    key="no-contact",
    label="Active organizations without an active contact",
    area="clients",
    route="clients:client-list",
    params=lambda reading: {"active": "yes", "contacts": "none"},
    query=_organizations,
    definition=lambda reading: (
        "Active client organizations with no active contact. Add the people the laboratory "
        "deals with there."
    ),
    icon="building",
    tone="warning",
    unit=("organization", "organizations"),
    audience=_client_roles,
    status="Incomplete",
)
CORRECTIVE_ACTIONS = Row(
    key="corrective-actions",
    label="My corrective actions",
    area="nonconformance",
    route="nonconformance:action-list",
    params=lambda reading: {"show": "mine"},
    query=_corrective_actions,
    definition=lambda reading: (
        "Open actions on nonconformances that are assigned to you. Overdue: the due date has "
        "passed."
    ),
    icon="tools",
    tone="info",
    unit=("action", "actions"),
    module="nonconformance",
    oldest=lambda reading: "due_on",
    oldest_label="Earliest due",
    parts=(Part("overdue", "overdue", lambda reading: Q(due_on__lt=reading.today)),),
)
CAPA_ACTIONS = Row(
    key="capa-actions",
    label="My CAPA actions",
    area="nonconformance",
    route="nonconformance:capa-action-list",
    params=lambda reading: {"show": "mine"},
    query=_capa_actions,
    definition=lambda reading: (
        "Planned or open actions of CAPA plans that are yours. Overdue: an open action whose "
        "due date has passed."
    ),
    icon="check2",
    tone="info",
    unit=("action", "actions"),
    module="nonconformance",
    oldest=lambda reading: "due_on",
    oldest_label="Earliest due",
    parts=(
        Part(
            "overdue", "overdue", lambda reading: _open_capa_action() & Q(due_on__lt=reading.today)
        ),
    ),
)
TO_READ = Row(
    key="to-read",
    label="Documents to read",
    area="documents",
    route="documents:to-read",
    params=lambda reading: {},
    query=_to_read,
    definition=lambda reading: (
        "Versions of controlled documents in effect that you are asked to read and have not "
        "acknowledged yet. The oldest is the earliest day you were asked."
    ),
    icon="file-earmark-text",
    tone="info",
    unit=("document", "documents"),
    module="documents",
    oldest=lambda reading: "asked_on",
    oldest_label="Asked on",
)
FINDINGS_OVERDUE = Row(
    key="findings-overdue",
    label="Findings with an overdue response",
    area="internal_audits",
    route="internal_audits:finding-list",
    params=lambda reading: {"show": "mine-overdue"},
    query=_findings,
    definition=lambda reading: (
        "Open findings of audits you are named on, as an auditor or as the manager of what was "
        "audited, whose response date has passed."
    ),
    icon="journal-text",
    tone="danger",
    unit=("finding", "findings"),
    module="internal_audits",
    oldest=lambda reading: "respond_by",
    oldest_label="Earliest response date",
)
SOFTWARE_REVIEWS_OVERDUE = Row(
    key="my-overdue-software-reviews",
    label="My overdue software reviews",
    area="labeval",
    route="labeval:review-list",
    params=lambda reading: {"mine": "1", "due": "overdue"},
    query=software_reviews,
    definition=lambda reading: "Periodic reviews of software you own whose due date has passed.",
    icon="clock-history",
    tone="danger",
    unit=("review", "reviews"),
    module="labeval",
    oldest=lambda reading: "due_on",
    oldest_label="Earliest due",
    past_due=True,
)
SOFTWARE_REVIEWS_DUE = Row(
    key="my-upcoming-software-reviews",
    label="My software reviews due within 30 days",
    area="labeval",
    route="labeval:review-list",
    params=lambda reading: {"mine": "1", "due": "soon"},
    query=software_reviews,
    definition=lambda reading: (
        "Periodic reviews of software you own due from today through 30 days from today."
    ),
    icon="clock-history",
    tone="warning",
    unit=("review", "reviews"),
    module="labeval",
    oldest=lambda reading: "due_on",
    oldest_label="Earliest due",
)

MY_WORK = Dashboard(
    key="my-work",
    title="My work",
    offer_new_client=True,
    sections=(
        Section(
            "work",
            "Your work",
            (
                MY_OPEN,
                TO_DECIDE,
                MY_TASKS,
                WAITING_FOR_ANSWER,
                UNASSIGNED,
                COMPLAINTS_UNDECIDED,
                NO_CONTACT,
                CORRECTIVE_ACTIONS,
                CAPA_ACTIONS,
                TO_READ,
                FINDINGS_OVERDUE,
                SOFTWARE_REVIEWS_OVERDUE,
                SOFTWARE_REVIEWS_DUE,
            ),
        ),
        Section("risk", "At risk", (WAITING_ON_CLIENT,)),
    ),
)


def _catalog():
    # Dashboards use the lists' own filter forms and queries. Wait to load their
    # declarations until all those views (including the ticket lists) can be imported.
    from . import client_accounts, desk_oversight, quality_work, setup_boards

    return (
        MY_WORK,
        desk_oversight.board(),
        client_accounts.board(),
        quality_work.board(),
        *setup_boards.boards(),
    )


DASHBOARDS = SimpleLazyObject(_catalog)
