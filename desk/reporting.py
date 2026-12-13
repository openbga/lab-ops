"""Monthly desk measures from one ordinary ticket reading, shared by the page and CSV."""

from calendar import monthrange
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.core.exceptions import PermissionDenied
from django.db.models import (
    Aggregate,
    BigIntegerField,
    Case,
    Count,
    Exists,
    F,
    Func,
    Max,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
    Window,
)
from django.db.models.functions import Coalesce, Concat, Least, NullIf, Trim
from django.utils import timezone

from accounts.roles import effective_roles
from jobs.actor import is_system_account
from work_time.models import TimeEntry

from .date_filters import between_dates
from .models import (
    ANSWERED_AT_INTAKE,
    REACHED_OUTCOMES,
    AuthorCapacity,
    Channel,
    EntryKind,
    RequestEntry,
)
from .performance import RESOLVED, resolution_result, response_result
from .problem_reasons.models import CATEGORY_KEYS
from .rating_models import Rating, RatingInvitation
from .selectors import staff_requests

PAGE_SIZE = 50
REPORT_SLUGS = (
    "tickets-team",
    "tickets-category",
    "tickets-client",
    "client-service",
    "tickets-channel",
    "problem-reasons",
    "targets",
    "elapsed",
    "service-ratings",
    "complaints",
    "work-person",
    "work-team",
    "work-category",
    "work-client",
)


@dataclass(frozen=True)
class Month:
    start: date
    end: date
    current: bool

    @classmethod
    def through(cls, start, today):
        if start.day != 1 or start > today:
            raise ValueError("Choose the first day of the current month or an earlier month.")
        last = start.replace(day=monthrange(start.year, start.month)[1])
        return cls(start, min(last, today), today <= last)

    def dates(self, field):
        return between_dates(field, self.start, self.end)


@dataclass(frozen=True)
class Table:
    slug: str
    title: str
    definition: str
    headers: tuple[str, ...]
    rows: Iterable[tuple]
    total: int | None = None
    group_count: int = 2
    page: int = 1

    @property
    def has_next(self):
        return self.page * PAGE_SIZE < self.group_count

    @property
    def has_previous(self):
        return self.page > 1


class MonthlyReports:
    """Construct with reading_account(request) and finish all reads inside one_reading()."""

    def __init__(self, user, *, now):
        if is_system_account(user):
            raise PermissionDenied
        roles = effective_roles(user)
        self._tickets = staff_requests(user, roles=roles).filter(category__is_restricted=False)
        self.lead_only = "supervisor" not in roles
        if self.lead_only:
            teams = user.team_memberships.filter(is_lead=True).order_by().values("team_id")
            if not teams.exists():
                raise PermissionDenied
            self._tickets = self._tickets.filter(team_id__in=teams)
        self.now = now
        self.today = timezone.localdate(now, timezone.get_default_timezone())

    def month(self, start):
        return Month.through(start, self.today)

    def tables(self, period, *, pages=None):
        pages = pages or {}
        return tuple(self._table(period, slug, pages.get(slug, 1)) for slug in self.slugs)

    def export(self, period, slug):
        """Stream a single report within this reading. Never apply page limits to a CSV."""
        if slug not in self.slugs:
            raise KeyError(slug)
        return self._table(period, slug, None)


class DeskReports(MonthlyReports):
    slugs = REPORT_SLUGS

    def _table(self, period, slug, page):
        if slug == "client-service":
            return _client_service(self._tickets, period, page, self.now)
        if slug == "problem-reasons":
            return problem_reasons(self._tickets, period, page)
        if slug == "targets":
            return _targets(self._tickets, period, self.now)
        if slug == "elapsed":
            return _elapsed(self._tickets, period)
        if slug == "service-ratings":
            return _ratings(self._tickets, period)
        if slug == "complaints":
            return _complaints(self._tickets, period)
        return _breakdown(self._tickets, period, slug, page)


def target_counts(period: Month, now: datetime) -> dict[str, Count]:
    """Aggregate on ordinary, unrestricted tickets, one row per ticket."""
    response = period.dates("clock__first_response_due_at")
    resolution = period.dates("resolved_at")
    return {
        "response_due": Count("pk", filter=response & response_result("clock", now)),
        "response_met": Count("pk", filter=response & response_result("met", now)),
        "response_missed": Count("pk", filter=response & response_result("missed", now)),
        "resolution_met": Count("pk", filter=resolution & resolution_result("met")),
        "resolution_missed": Count("pk", filter=resolution & resolution_result("missed")),
    }


def _response_pending(counts: Mapping[str, int]) -> int:
    return counts["response_due"] - counts["response_met"] - counts["response_missed"]


def _targets(tickets, period, now):
    results = tickets.aggregate(**target_counts(period, now))
    return Table(
        "targets",
        "Service targets",
        "First responses count by due date. Late answers and overdue unanswered tickets "
        "miss the target. Pending means unanswered and due today, still within time. "
        "Resolutions count by latest resolution date. Reopening clears that date. "
        "Only tickets with the relevant target and deadline count.",
        ("Target", "Met", "Missed", "Pending"),
        (
            (
                "First response",
                results["response_met"],
                results["response_missed"],
                _response_pending(results),
            ),
            ("Resolution", results["resolution_met"], results["resolution_missed"], None),
        ),
    )


def _ratings(tickets, period):
    # Eligibility belongs to the resolution. Visibility follows the ticket as it stands now.
    counts = RatingInvitation.objects.filter(
        period.dates("resolved_at"),
        resolution__request__in=tickets.exclude(category__preset="privacy"),
    ).aggregate(
        eligible=Count("pk"),
        responses=Count("decision__rating"),
        **{choice: Count("pk", filter=Q(decision__rating=choice)) for choice in Rating},
    )
    return Table(
        "service-ratings",
        "Service ratings",
        "Each eligible portal resolution counts once in the month it was resolved, "
        "even if the ticket reopens or the rating arrives later. Skips and unanswered "
        "questions add no response. Restricted and privacy tickets are excluded.",
        ("Measure", "Count"),
        (
            ("Eligible resolutions", counts["eligible"]),
            ("Responses", counts["responses"]),
            *((choice.label, counts[choice]) for choice in Rating),
        ),
        group_count=2 + len(Rating),
    )


def complaint_counts(period: Month) -> dict[str, Count]:
    """Count each activity independently on ordinary, unrestricted tickets."""
    complaint = Q(is_complaint=True)
    return {
        "complaints_opened": Count("pk", filter=complaint & period.dates("created_at")),
        "complaints_closed": Count("pk", filter=complaint & period.dates("closed_at")),
    }


def _complaints(tickets, period):
    results = tickets.aggregate(**complaint_counts(period))
    return Table(
        "complaints",
        "Complaints",
        "Tickets currently marked as complaints count by the date they opened and separately "
        "by the date they closed. A ticket can count in both rows.",
        ("Activity", "Complaints"),
        (("Opened", results["complaints_opened"]), ("Closed", results["complaints_closed"])),
    )


def _first_response():
    """Use the recorded clock when available. Otherwise follow the same rules as
    service_levels.clocks.entry_added and rules.sync_status, including a resolution
    that has since been reopened. Withdrawal never rewrites the time a reply was sent.
    """
    entries = RequestEntry.objects.filter(request_id=OuterRef("pk"))
    opening = (
        RequestEntry.objects.filter(request_id=OuterRef("request_id"))
        .exclude(kind=EntryKind.EVENT)
        .values("pk")[:1]
    )
    responded = entries.exclude(pk=Subquery(opening)).filter(
        Q(kind=EntryKind.REPLY, author_capacity=AuthorCapacity.LABORATORY)
        | Q(kind=EntryKind.CONTACT, contact_outcome__in=REACHED_OUTCOMES)
        | Q(RESOLVED, kind=EntryKind.EVENT, event_action="status_changed")
    )
    return Coalesce(
        "clock__first_response_met_at",
        Case(When(channel__in=ANSWERED_AT_INTAKE, then="created_at")),
        Least("resolved_at", Subquery(responded.values("created_at")[:1])),
    )


class _Middle(Aggregate):
    """PostgreSQL returns the lower middle value. Reverse the order for the upper one."""

    template = "PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY %(expressions)s)"


def _duration(first, second=None):
    """Hours without a 24-hour wrap. Keep even a median half microsecond exact."""
    if first is None:
        return None
    second = first if second is None else second
    ticks = ((first + second) // timedelta(microseconds=1)) * 5
    seconds, fraction = divmod(ticks, 10_000_000)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02}:{seconds:02}.{fraction:07}".rstrip("0").rstrip(".")


def _elapsed_row(tickets, period, title, stamp):
    rows = tickets.filter(period.dates(stamp)).annotate(elapsed=F(stamp) - F("created_at"))
    results = rows.aggregate(
        tickets=Count("pk"),
        lower=_Middle("elapsed"),
        upper=_Middle(F("elapsed").desc()),
        longest=Max("elapsed"),
    )
    return (
        title,
        results["tickets"],
        _duration(results["lower"], results["upper"]),
        _duration(results["longest"]),
    )


def _elapsed(tickets, period):
    # Check for activity in this month before searching an older ticket's timeline
    # from the beginning. The (request, created_at) index supports this range check.
    activity = RequestEntry.objects.filter(period.dates("created_at"), request=OuterRef("pk"))
    candidates = tickets.filter(
        period.dates("clock__first_response_met_at")
        | period.dates("created_at")
        | period.dates("resolved_at")
        | Exists(activity)
    )
    return Table(
        "elapsed",
        "Elapsed time",
        "From opening to the first response or latest resolution recorded in this period. "
        "Includes pauses, closed hours and tickets without targets. Phone and in-person "
        "tickets have zero response time. A resolution also counts as a first response "
        "if there was no earlier answer.",
        ("Milestone", "Tickets", "Median (h:mm:ss)", "Longest (h:mm:ss)"),
        (
            _elapsed_row(
                candidates.annotate(answered_at=_first_response()),
                period,
                "First response",
                "answered_at",
            ),
            _elapsed_row(tickets, period, "Resolution", "resolved_at"),
        ),
    )


# Group by identity as well as the label, including where two organizations share a name.
_DIMENSIONS = {
    "team": ("Team", ("team__name", "team_id")),
    "client": ("Client organization", ("client__name", "client__account_number", "client_id")),
    "category": ("Category", ("category__parent__name", "category__name", "category_id")),
    "channel": ("Channel", ("channel",)),
    "person": ("Person", ("worker_name", "person__username")),
}


def _label(dimension, values, repeated):
    if dimension == "person":
        name, username = values
        return f"{name} ({username})" if repeated and name != username else name
    if dimension == "client":
        name, code, pk = values
        if pk is None:
            return "No client organization"
        if repeated:
            return f"{name} ({code})" if code else f"{name} (organization #{pk})"
        return name
    if dimension == "channel":
        return Channel(values[0]).label
    if dimension == "category":
        return " / ".join(name for name in values[:2] if name)
    return values[0]


class _LabelCount(Aggregate):
    template = "COUNT(*) OVER (PARTITION BY %(expressions)s)"
    output_field = BigIntegerField()


def _client_service(tickets, period, page, now):
    heading, fields = _DIMENSIONS["client"]
    opened = period.dates("created_at")
    targets = target_counts(period, now)
    complaints = complaint_counts(period)
    # Include earlier tickets with activity this month. The clock is one-to-one.
    activity = (
        opened
        | targets["response_due"].filter
        | targets["resolution_met"].filter
        | targets["resolution_missed"].filter
        | complaints["complaints_closed"].filter
    )
    groups = (
        tickets.filter(activity)
        .values(*fields)
        .annotate(tickets_opened=Count("pk", filter=opened), **targets, **complaints)
        .annotate(names=_LabelCount(fields[0]))
        .order_by("-tickets_opened", *fields)
    )
    columns = (
        "client-service",
        "Service by client",
        "First responses count by due date and resolutions by latest resolution date. "
        "Only tickets with the relevant target and deadline count toward these measures. "
        "Pending responses are still within time. Complaints count by opening and closing date.",
        (
            heading,
            "Tickets opened",
            "First responses met",
            "First responses missed",
            "First responses pending",
            "Resolutions met",
            "Resolutions missed",
            "Complaints opened",
            "Complaints closed",
        ),
    )

    def rows(data):
        for group in data:
            values = tuple(group[field] for field in fields)
            yield (
                _label("client", values, group["names"] > 1),
                group["tickets_opened"],
                group["response_met"],
                group["response_missed"],
                _response_pending(group),
                group["resolution_met"],
                group["resolution_missed"],
                group["complaints_opened"],
                group["complaints_closed"],
            )

    return grouped_table(columns, groups, rows, page)


def _breakdown(tickets, period, slug, page):
    measure, dimension = slug.split("-")
    heading, fields = _DIMENSIONS[dimension]
    if measure == "work":
        # Resolve correction chains before counting dates. A replacement can move the work
        # into another month or cancel it altogether. The original worker keeps the credit.
        records = TimeEntry.objects.filter(
            ticket__in=tickets,
            correction__isnull=True,
            minutes__gt=0,
            worked_on__range=(period.start, period.end),
        )
        if dimension == "person":
            full_name = Trim(Concat("person__first_name", Value(" "), "person__last_name"))
            records = records.annotate(
                worker_name=Coalesce(NullIf(full_name, Value("")), "person__username")
            )
        else:
            fields = tuple(f"ticket__{field}" for field in fields)
        aggregate = Sum("minutes")
        title, unit = "Time worked", "Minutes"
        definition = "Minutes by work date, including corrections and excluding cancelled time."
    else:
        records = tickets.filter(period.dates("created_at"))
        aggregate = Count("pk")
        title, unit = "Tickets opened", "Tickets"
        definition = "Tickets logged during this period, using their current details."

    groups = records.values(*fields).annotate(amount=aggregate).order_by("-amount", *fields)
    # Only disambiguate names repeated within the authorized groups, across all pages.
    if dimension in ("client", "person"):
        groups = groups.annotate(names=_LabelCount(fields[0]))
    columns = (slug, f"{title} by {heading.lower()}", definition, (heading, unit))

    def rows(data):
        for group in data:
            values = tuple(group[field] for field in fields)
            yield _label(dimension, values, group.get("names", 1) > 1), group["amount"]

    return grouped_table(columns, groups, rows, page, with_total=True)


def problem_reasons(tickets, period, page, *, client=None):
    """Use the caller's ordinary staff scope, narrowed to led teams for lead-only reports."""
    tickets = tickets.filter(
        period.dates("created_at"),
        category__key__in=CATEGORY_KEYS,
        category__is_restricted=False,
    )
    fields = (
        "site__name",
        "site__code",
        "site_id",
        *_DIMENSIONS["category"][1],
        "problem_reason__name",
        "problem_reason_id",
    )
    headers = ("Site", "Category", "Problem reason", "Tickets")
    if client is None:
        fields = (*_DIMENSIONS["client"][1], *fields)
        headers = ("Client organization", *headers)
    else:
        tickets = tickets.filter(client=client)
    groups = tickets.values(*fields).annotate(amount=Count("pk")).order_by("-amount", *fields)
    columns = (
        "problem-reasons",
        "Problem reasons",
        "Tickets opened this month in the sample problem and requisition categories, "
        "using their current site and reason. Restricted categories are excluded.",
        headers,
    )

    def rows(data):
        for group in data:
            # Keep names distinguishable across pages, including sites with no code.
            organization = ()
            if client is None:
                values = tuple(group[field] for field in _DIMENSIONS["client"][1])
                organization = (_label("client", values, repeated=True),)
            site = "No site"
            if group["site_id"] is not None:
                code = group["site__code"] or f"site #{group['site_id']}"
                site = f"{group['site__name']} ({code})"
            category = _label(
                "category", tuple(group[f] for f in _DIMENSIONS["category"][1]), False
            )
            reason = group["problem_reason__name"] or "No reason recorded"
            if group["problem_reason_id"] and reason == "No reason recorded":
                reason += f" (reason #{group['problem_reason_id']})"
            yield (*organization, site, category, reason, group["amount"])

    return grouped_table(columns, groups, rows, page, with_total=True)


def grouped_table(columns, groups, rows, page, *, with_total=False):
    """Page ordered groups, or stream every row for an export."""
    if page is None:
        return Table(*columns, rows(groups.iterator()))

    # Window totals see the complete grouped result before LIMIT/OFFSET, without a separate
    # scan of the authorized tickets for the number of pages or the grand total.
    groups = groups.annotate(group_count=Window(Count("*")))
    if with_total:
        groups = groups.annotate(
            total=Func(
                "amount", template="SUM(%(expressions)s) OVER ()", output_field=BigIntegerField()
            ),
        )
    offset = (page - 1) * PAGE_SIZE
    data = list(groups[offset : offset + PAGE_SIZE])
    if not data and page != 1:
        page = 1
        data = list(groups[:PAGE_SIZE])
    total = (data[0]["total"] if data else 0) if with_total else None
    count = data[0]["group_count"] if data else 0
    return Table(*columns, tuple(rows(data)), total, count, page)
