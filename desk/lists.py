"""The request list: its filters, system views, columns and order, shared by the list page, the
previous/next links of the request page, saved views and the dashboard counts.

Every query starts from desk.selectors.staff_requests(user); filters only narrow it.
"""

from datetime import date
from functools import cache, cached_property, partial

from django import forms
from django.contrib.postgres.fields import ArrayField
from django.db.models import (
    BigIntegerField,
    Case,
    CharField,
    Exists,
    F,
    Func,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, Coalesce
from django.db.models.lookups import GreaterThanOrEqual
from django.utils import timezone

from approvals.selectors import APPROVAL_RESULTS, with_approval_state
from clients.account_filters import AccountOwnerFilter, filter_owner
from clients.models import Client, ClientSite
from core.forms import SearchFilter, StaffChoiceField
from core.grids import GridRequest
from core.lists import list_rows, narrow
from core.lookups import RemoteSelect
from locations.models import PerformingLaboratory, Region, locations_enabled
from region_access.clients import staff_clients
from service_levels.selectors import CLOCK_STATES, annotate_clock_state, filter_clock_state
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team
from work_time.models import TimeEntry

from .date_filters import between_dates, laboratory_day_start
from .local_days import after_days, age_days
from .models import (
    REACHED_OUTCOMES,
    AuthorCapacity,
    ContactDirection,
    EntryKind,
    RequestEntry,
    ServiceRequest,
    ShiftHandover,
    Status,
)
from .performance import (
    PERFORMANCE_DATES,
    PERFORMANCE_FIELDS,
    PerformanceFilter,
    filter_performance,
)
from .permissions import is_supervisor
from .selectors import staff_requests
from .tagging.models import TicketTag, TicketTagAssignment

ACTIVE = (Status.OPEN, Status.WAITING_CLIENT, Status.WAITING_THIRD_PARTY)
RECENTLY_CLOSED_DAYS = 7
DEFAULT_SORT = "-updated_at"
# Rank the state once in PostgreSQL. Comparing a CASE for each rank would repeat the
# expression for both clocks for each group. This sort applies before pagination.
CLOCK_GROUP = Func(
    Value(
        ["overdue", "due_soon", "on_track", "paused", "met", "missed", "none"],
        output_field=ArrayField(CharField()),
    ),
    F("clock_state"),
    function="array_position",
    output_field=IntegerField(),
)
COLUMNS = {
    "number": "pk",
    "subject": "subject",
    "client": "client__name",
    "category": "category__name",
    "status": "status",
    "priority": "priority_rank",
    "team": "team__name",
    "region": "region__name",
    "laboratory": "laboratory__name",
    "assignee": "assignee__first_name",
    "created_at": "created_at",
    "updated_at": "updated_at",
    "clock": (CLOCK_GROUP, "clock_due_at"),
    "time_worked": "worked_minutes",
}
SEARCH_FIELDS = (
    "number",
    "subject",
    "client__name",
    "client__account_number",
    "contact__name",
    "reported_by",
    "client_reference",
)


def my_teams(user):
    return Team.objects.filter(memberships__user=user)


def _assignment_events():
    return RequestEntry.objects.filter(
        request=OuterRef("pk"),
        kind=EntryKind.EVENT,
        event_action__in=("created", "assigned"),
    )


def needs_review():
    """Complaints without a review that counts: never reviewed, or reviewed by someone who has
    been the request's assignee or has recorded or revised its decision
    (desk.services.review_counts, in SQL; the stored decision author never is the reviewer, by
    the complaint_review_independent constraint)."""
    reviewer_assigned = (
        _assignment_events()
        .annotate(
            assignee_ref=Cast(KeyTextTransform("assignee_id", "event_data"), BigIntegerField())
        )
        .filter(assignee_ref=OuterRef("complaint_review__reviewed_by"))
    )
    reviewer_decided = RequestEntry.objects.filter(
        request=OuterRef("pk"),
        kind=EntryKind.EVENT,
        event_action="complaint_decided",
        author=OuterRef("complaint_review__reviewed_by"),
    )
    return Q(is_complaint=True) & (
        Q(complaint_review__reviewed_at__isnull=True)
        | Q(assignee=F("complaint_review__reviewed_by"))
        | Q(Exists(reviewer_assigned))
        | Q(Exists(reviewer_decided))
    )


def awaiting_review_by(user):
    """Complaints whose decision is recorded and whose review this user may give: they are a
    supervisor, never recorded or revised the decision and have never been its assignee
    (desk.services.review_refusal, in SQL). Nothing for anyone else."""
    if not is_supervisor(user):
        return Q(pk__in=[])
    was_assignee = _assignment_events().filter(event_data__assignee_id=user.pk)
    decided = RequestEntry.objects.filter(
        request=OuterRef("pk"),
        kind=EntryKind.EVENT,
        event_action="complaint_decided",
        author=user,
    )
    return (
        needs_review()
        & ~Q(complaint_review__decision="")
        & Q(complaint_review__isnull=False)
        & ~Q(complaint_review__decided_by=user)
        & ~Q(assignee=user)
        & ~Q(Exists(was_assignee))
        & ~Q(Exists(decided))
    )


def _client_messages():
    """The entries of a ticket (OuterRef "pk") in which the client spoke to the laboratory: a
    reply written in the client's capacity (the portal) or a logged contact from the client. A
    reply withdrawn from client view is no longer part of the conversation."""
    return RequestEntry.objects.filter(
        Q(kind=EntryKind.REPLY, author_capacity=AuthorCapacity.CLIENT, withdrawn_at__isnull=True)
        | Q(kind=EntryKind.CONTACT, contact_direction=ContactDirection.FROM_CLIENT),
        request=OuterRef("pk"),
    )


def _laboratory_answers():
    """The entries of a ticket (OuterRef "pk") in which the laboratory answered the client: a reply
    in the laboratory's capacity that was not withdrawn, or a logged contact to the client that
    reached it (REACHED_OUTCOMES, the contacts that count as a first response). A call with no
    answer or a message left answers nothing."""
    return RequestEntry.objects.filter(
        Q(
            kind=EntryKind.REPLY,
            author_capacity=AuthorCapacity.LABORATORY,
            withdrawn_at__isnull=True,
        )
        | Q(
            kind=EntryKind.CONTACT,
            contact_direction=ContactDirection.TO_CLIENT,
            contact_outcome__in=REACHED_OUTCOMES,
        ),
        request=OuterRef("pk"),
    )


def waiting_for_answer(queryset):
    """Open or waiting tickets whose latest client-visible entry is the client's (a portal reply or
    a logged contact from the client) with no reply or reached contact from the laboratory after
    it, in timeline order (time, then entry). Annotated `answer_waiting_since`: the time of that
    entry of the client's, from which the wait is measured."""
    latest = _client_messages().order_by("-created_at", "-pk")
    queryset = queryset.annotate(
        answer_waiting_entry=Subquery(latest.values("pk")[:1]),
        answer_waiting_since=Subquery(latest.values("created_at")[:1]),
    )
    answered = _laboratory_answers().filter(
        Q(created_at__gt=OuterRef("answer_waiting_since"))
        | Q(created_at=OuterRef("answer_waiting_since"), pk__gt=OuterRef("answer_waiting_entry"))
    )
    return queryset.filter(status__in=ACTIVE, answer_waiting_entry__isnull=False).exclude(
        Exists(answered)
    )


def _waiting_on_client(queryset):
    """Measure from the latest change to Waiting on client, or creation if none was recorded."""
    changed = RequestEntry.objects.filter(
        request=OuterRef("pk"),
        kind=EntryKind.EVENT,
        event_action="status_changed",
        event_data__new=Status.WAITING_CLIENT,
    ).order_by("-created_at", "-pk")
    return queryset.annotate(
        client_waiting_since=Coalesce(Subquery(changed.values("created_at")[:1]), F("created_at"))
    ).filter(status=Status.WAITING_CLIENT)


def complaint_undecided():
    """Complaints that are not closed and have no decision recorded."""
    return (
        Q(is_complaint=True)
        & ~Q(status=Status.CLOSED)
        & (Q(complaint_review__isnull=True) | Q(complaint_review__decision=""))
    )


def _view_conditions(user, now=None):
    now = now or timezone.now()
    return {
        "my-open": Q(assignee=user, status__in=ACTIVE),
        "unassigned": Q(team__in=my_teams(user), assignee__isnull=True, status__in=ACTIVE),
        "my-teams": Q(team__in=my_teams(user), status__in=ACTIVE),
        "handovers": Q(team__in=my_teams(user), status__in=ACTIVE)
        & Q(
            Exists(ShiftHandover.objects.filter(entry__request=OuterRef("pk"), ending__isnull=True))
        ),
        "waiting-client": Q(status=Status.WAITING_CLIENT),
        "waiting-third-party": Q(status=Status.WAITING_THIRD_PARTY),
        "overdue": Q(status__in=ACTIVE, clock_state="overdue"),
        "complaints-review": needs_review() & ~Q(status=Status.CLOSED),
        "resolved": Q(status=Status.RESOLVED),
        "recently-closed": Q(
            GreaterThanOrEqual(after_days("closed_at", RECENTLY_CLOSED_DAYS), now),
            status=Status.CLOSED,
        ),
        "all": Q(),
    }


# key: (label, description for page help and the view picker)
SYSTEM_VIEWS = {
    "my-open": ("My open", "Assigned to you, not resolved or closed."),
    "unassigned": ("Unassigned in my teams", "In your teams, with nobody assigned."),
    "my-teams": ("My teams", "Everything open or waiting in your teams."),
    "handovers": ("Shift handovers", "Tickets with pending handovers in your teams."),
    "waiting-client": ("Waiting on client", "The client owes the next step."),
    "waiting-third-party": ("Waiting on third party", "An outsider owes the next step."),
    "overdue": ("Overdue", "Open or waiting tickets with a service clock past due."),
    "complaints-review": (
        "Complaints awaiting review",
        "Complaints whose independent review is still to come.",
    ),
    "resolved": ("Resolved not closed", "Resolved; close them when nothing more is owed."),
    "recently-closed": ("Recently closed", f"Closed in the last {RECENTLY_CLOSED_DAYS} days."),
    "all": ("All tickets", "Every ticket you may read."),
}
DEFAULT_VIEW = "my-open"

STATUS_FILTERS = [
    ("", "Any status"),
    ("active", "Open or waiting"),
    *Status.choices,
]
ASSIGNEE_FILTERS = [("", "Anyone"), ("me", "Me"), ("none", "Nobody")]
COMPLAINT_FILTERS = [
    ("", "Any"),
    ("yes", "Complaints"),
    ("no", "Not complaints"),
    ("undecided", "No decision recorded"),
    ("review", "Awaiting review"),
]
ANSWER_FILTERS = [("", "Any"), ("waiting", "Waiting for our answer")]
CLOCK_LABELS = {
    "overdue": "Overdue",
    "due_soon": "Due soon",
    "paused": "Paused",
    "on_track": "On track",
    "met": "Met",
    "missed": "Missed",
    "none": "No clock",
}


LOCATION_FILTERS = ("region", "laboratory", "group_by")
LOCATION_GROUPS = [
    ("", "No grouping"),
    ("region", "Region"),
    ("laboratory", "Performing laboratory"),
]


def grouped_columns(group_by):
    """One ordering for pagination, next and previous, including a column's own groups."""
    if group_by not in ("region", "laboratory"):
        return COLUMNS
    group = COLUMNS[group_by]
    columns = COLUMNS.copy()
    for key, field in COLUMNS.items():
        if key != group_by:
            columns[key] = (group, *field) if isinstance(field, tuple) else (group, field)
    return columns


class FilterChoices:
    """Lazy choices shared by the filters counted in one reading of the queue picker."""

    def __init__(self, user):
        self.user = user

    @cached_property
    def clients(self):
        return staff_clients(self.user)

    @cached_property
    def locations(self):
        return locations_enabled()

    @cached_property
    def regions(self):
        return [
            ("", "Any region"),
            ("none", "No region"),
            *((str(pk), name) for pk, name in Region.objects.values_list("pk", "name")),
        ]


DAY_FILTERS = ("waiting_over", "age_min", "age_max")


def _days_field(label):
    return forms.IntegerField(
        label=label,
        required=False,
        min_value=0,
        max_value=date.max.toordinal() - 1,
        widget=forms.NumberInput(attrs={"unit": "days"}),
    )


class RequestFilter(AccountOwnerFilter, PerformanceFilter, SearchFilter):
    # Carried by the toolbar's hidden inputs (grid_toolbar hidden=filter_form.hidden_fields), so
    # Apply keeps the system view, the sort and the page size.
    view = forms.ChoiceField(
        required=False,
        choices=[(key, label) for key, (label, _) in SYSTEM_VIEWS.items()],
        widget=forms.HiddenInput,
    )
    sort = forms.CharField(required=False, widget=forms.HiddenInput)
    per_page = forms.CharField(required=False, widget=forms.HiddenInput)
    saved = forms.CharField(required=False, widget=forms.HiddenInput)
    status = forms.ChoiceField(required=False, choices=STATUS_FILTERS)
    approval = forms.ChoiceField(
        required=False,
        choices=[("", "Any approval state"), *((state, state.label) for state in APPROVAL_RESULTS)],
    )
    team = forms.ModelChoiceField(
        required=False, queryset=Team.objects.all(), empty_label="Any team"
    )
    tag = forms.ModelChoiceField(
        required=False, queryset=TicketTag.objects.all(), empty_label="Any tag"
    )
    region = forms.ChoiceField(required=False)
    laboratory = forms.ModelChoiceField(
        label="Performing laboratory",
        required=False,
        queryset=PerformingLaboratory.objects.all(),
        empty_label="Any performing laboratory",
    )
    group_by = forms.ChoiceField(required=False, choices=LOCATION_GROUPS)
    assignee = forms.ChoiceField(required=False, choices=ASSIGNEE_FILTERS, label="Assigned to")
    person = StaffChoiceField(required=False, label="Person", empty_label="Any person")
    category = forms.ModelChoiceField(
        required=False,
        queryset=RequestCategory.objects.filter(parent__isnull=False),
        empty_label="Any category",
    )
    priority = forms.ChoiceField(required=False, choices=[("", "Any priority"), *Priority.choices])
    client = forms.ModelChoiceField(
        required=False,
        queryset=Client.objects.none(),
        widget=RemoteSelect("clients"),
        label="Organization",
        empty_label="Any organization",
    )
    site = forms.ModelChoiceField(
        required=False,
        queryset=ClientSite.objects.none(),
        widget=RemoteSelect("desk-sites"),
        empty_label="Any site",
    )
    oversight = forms.ChoiceField(
        required=False,
        label="Team oversight",
        choices=[("", "Any team"), ("yes", "Teams I oversee")],
    )
    unrestricted = forms.ChoiceField(
        required=False,
        label="Category access",
        choices=[("", "Any category"), ("yes", "Unrestricted categories only")],
    )
    complaint = forms.ChoiceField(required=False, choices=COMPLAINT_FILTERS, label="Complaints")
    clock = forms.ChoiceField(
        required=False,
        choices=[("", "Any clock"), *((s, CLOCK_LABELS[s]) for s in CLOCK_STATES)],
        label="Service clock",
    )
    answer = forms.ChoiceField(required=False, choices=ANSWER_FILTERS, label="Our answer")
    time_worked = forms.ChoiceField(
        required=False,
        label="Time worked",
        choices=[("", "Any"), ("with", "With time"), ("none", "No time")],
    )
    waiting_before = forms.DateField(
        required=False,
        label="Waiting on client since before",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    waiting_over = _days_field("Waiting on client longer than")
    age_min = _days_field("Minimum ticket age")
    age_max = _days_field("Maximum ticket age")
    created_from = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    created_to = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    date_ranges = ("created", *PERFORMANCE_DATES)

    def __init__(self, *args, user, choices_for=FilterChoices, **kwargs):
        super().__init__(*args, **kwargs)
        self.options = choices_for(user)
        self.fields["region"].choices = lambda: self.options.regions
        # The remote choices need a scoped query only for a selected value. In
        # particular, a dashboard count without a client filter needs no directory read.
        if self.data.get("client") or self.data.get("site"):
            clients = self.options.clients
            self.fields["client"].queryset = clients
            self.fields["site"].queryset = ClientSite.objects.filter(
                client__in=clients
            ).select_related("client")
        self.fields["created_from"].label = "Created from"
        self.fields["created_to"].label = "Created to"

    def clean(self):
        data = super().clean()
        lo, hi = data.get("age_min"), data.get("age_max")
        if lo is not None and hi is not None and lo > hi:
            self.add_error("age_max", "Maximum age must be at least the minimum age.")
        if any(data.get(key) for key in LOCATION_FILTERS) and not self.options.locations:
            raise forms.ValidationError("Regions and performing laboratories are not configured.")
        return data


# Filters a saved view may store: the list's own and its system view, not sort or page size.
SAVED_FILTERS = tuple(
    name for name in RequestFilter.base_fields if name not in ("sort", "per_page", "saved")
)
INLINE = ("status", "assignee")
MORE = (
    "approval",
    "team",
    "oversight",
    "person",
    "category",
    "tag",
    "priority",
    "client",
    "site",
    "account_owner",
    "owner_person",
    "unrestricted",
    "complaint",
    "clock",
    "time_worked",
    "answer",
    "waiting_before",
    "created_from",
    "created_to",
    *PERFORMANCE_FIELDS,
)
FILTER_FIELDS = {
    "team": "team",
    "laboratory": "laboratory",
    "person": "assignee",
    "category": "category",
    "client": "client",
}


def base_queryset(user, *, roles=None):
    return (
        staff_requests(user, roles=roles)
        .select_related(
            "client", "site", "contact", "category", "team", "assignee", "region", "laboratory"
        )
        .annotate(
            priority_rank=Case(
                When(priority=Priority.URGENT, then=Value(4)),
                When(priority=Priority.HIGH, then=Value(3)),
                When(priority=Priority.NORMAL, then=Value(2)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
    )


def _time_worked(queryset, choice, *, include_total):
    current = TimeEntry.objects.filter(ticket=OuterRef("pk"), correction__isnull=True)
    if choice:
        has_time = Exists(current.filter(minutes__gt=0))
        queryset = queryset.filter(has_time if choice == "with" else ~has_time)
    if include_total:
        # Keep the sum independent of the other relations in the ticket list query.
        totals = current.order_by().values("ticket").annotate(total=Sum("minutes")).values("total")
        queryset = queryset.annotate(
            worked_minutes=Coalesce(Subquery(totals), 0, output_field=BigIntegerField())
        )
    return queryset


def refine(user, now=None, *, counts_only=False):
    """list_response's refine for this user: the system view and the non-trivial filters. Every
    condition that reads the time (the service clocks, Recently closed) reads one moment: `now`
    where the caller counts at a moment of its own (a dashboard's reading), else the moment the
    filters are applied."""

    @cache
    def supervisor():
        return is_supervisor(user)

    @cache
    def review_condition():
        # Multiple saved queues in a reading share the same supervisor check.
        return awaiting_review_by(user)

    def apply(queryset, cleaned):
        moment = now or timezone.now()
        view = cleaned.get("view") or DEFAULT_VIEW
        if view == "overdue":
            queryset = annotate_clock_state(queryset, moment)
        queryset = queryset.filter(_view_conditions(user, moment)[view])
        status = cleaned.get("status")
        if status == "active":
            queryset = queryset.filter(status__in=ACTIVE)
        elif status:
            queryset = queryset.filter(status=status)
        if not counts_only or cleaned.get("approval"):
            queryset = with_approval_state(queryset)
        if cleaned.get("approval"):
            queryset = queryset.filter(approval_state=cleaned["approval"])
        if cleaned.get("assignee") == "me":
            queryset = queryset.filter(assignee=user)
        elif cleaned.get("assignee") == "none":
            queryset = queryset.filter(assignee__isnull=True)
        if tag := cleaned.get("tag"):
            tagged = TicketTagAssignment.objects.filter(ticket=OuterRef("pk"), tag=tag)
            queryset = queryset.filter(Exists(tagged))
        if cleaned.get("priority"):
            queryset = queryset.filter(priority=cleaned["priority"])
        if cleaned.get("site"):
            queryset = queryset.filter(site=cleaned["site"])
        if cleaned.get("oversight") == "yes" and not supervisor():
            queryset = queryset.filter(
                team__in=Team.objects.filter(memberships__user=user, memberships__is_lead=True)
            )
        if cleaned.get("unrestricted") == "yes":
            queryset = queryset.filter(category__is_restricted=False)
        queryset = filter_owner(queryset, cleaned, user, prefix="client__")
        if region := cleaned.get("region"):
            queryset = queryset.filter(region_id=None if region == "none" else region)
        complaint = cleaned.get("complaint")
        if complaint == "yes":
            queryset = queryset.filter(is_complaint=True)
        elif complaint == "no":
            queryset = queryset.filter(is_complaint=False)
        elif complaint == "undecided":
            queryset = queryset.filter(complaint_undecided())
        elif complaint == "review":
            queryset = queryset.filter(review_condition())
        if cleaned.get("clock"):
            queryset = filter_clock_state(queryset, cleaned["clock"], moment)
        if cleaned.get("answer") == "waiting":
            queryset = waiting_for_answer(queryset)
        before, over = cleaned.get("waiting_before"), cleaned.get("waiting_over")
        if before or over is not None:
            queryset = _waiting_on_client(queryset)
            if before:
                queryset = queryset.filter(client_waiting_since__lt=laboratory_day_start(before))
            if over is not None:
                queryset = queryset.alias(wait_age=age_days("client_waiting_since", moment)).filter(
                    wait_age__gt=over
                )
        lo, hi = cleaned.get("age_min"), cleaned.get("age_max")
        if lo is not None or hi is not None:
            queryset = queryset.alias(ticket_age=age_days("created_at", moment)).filter(
                ticket_age__gte=lo or 0
            )
            if hi is not None:
                queryset = queryset.filter(ticket_age__lte=hi)
        if cleaned.get("created_from") or cleaned.get("created_to"):
            queryset = queryset.filter(
                between_dates("created_at", cleaned.get("created_from"), cleaned.get("created_to"))
            )
        queryset = filter_performance(queryset, cleaned, moment)
        if not counts_only or cleaned.get("time_worked"):
            queryset = _time_worked(
                queryset, cleaned.get("time_worked"), include_total=not counts_only
            )
        if counts_only:
            return queryset
        if group := cleaned.get("group_by"):
            queryset = queryset.annotate(location_group=F(group))
        return annotate_clock_state(queryset, moment)

    return apply


def ordered_requests(user, params):
    """The requests the list shows for `params` (a QueryDict), in its order, or none when a
    filter is invalid. Used for previous/next on the request page."""
    rows = validated_queue(user, params)
    return rows if rows is not None else ServiceRequest.objects.none()


def validated_queue(user, params):
    """The complete ordered list before pagination. Distinguish invalid filters from
    a valid empty queue so downloads can refuse stale values instead of exporting them."""
    try:
        grid = GridRequest.parse(params, COLUMNS, DEFAULT_SORT)
    except ValueError:
        return None
    data = params.copy()
    data["q"] = grid.query
    form = RequestFilter(data, user=user)
    if not form.is_valid():
        return None
    queryset = narrow(
        base_queryset(user),
        form.cleaned_data,
        search_fields=SEARCH_FIELDS,
        filter_fields=FILTER_FIELDS,
        refine=refine(user),
    )
    return grid.ordered(queryset, grouped_columns(form.cleaned_data.get("group_by")))


def list_query(user, now=None, *, counts_only=False, roles=None):
    """The ticket list's query for `user`, as its page (desk.views.request_list) passes it to
    core.lists.list_response and a dashboard row to core.lists.list_rows. `now`: the moment the
    service clocks are read at (refine). For the queue counts, omit the annotations needed
    only to render a ticket, retaining all the ones its filters use. A dashboard may
    supply the user's roles from the same reading as its counts."""
    return {
        "queryset": base_queryset(user, roles=roles),
        "form_class": partial(RequestFilter, user=user),
        "search_fields": SEARCH_FIELDS,
        "filter_fields": FILTER_FIELDS,
        "refine": refine(user, now, counts_only=counts_only),
    }


def view_queryset(user, params, now=None):
    """The requests a list opened with `params` (a dict of filters) shows this user, unordered:
    the view picker's counts and the dashboard's rows count exactly what the list shows. `now`:
    the moment the conditions that read the time are read at (refine)."""
    return list_rows(params, **list_query(user, now=now))


def view_count(user, key, now=None):
    """Count one system view. The queue picker counts them together (desk.queues)."""
    return view_queryset(user, {"view": key}, now=now).count()
