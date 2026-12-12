"""Monthly counts for tickets that started with an approval plan."""

from decimal import Decimal, localcontext
from itertools import groupby
from operator import itemgetter

from django.db.models import Case, Count, Exists, F, Max, OuterRef, Q, When, Window
from django.db.models.functions import DenseRank

from approvals.runtime_models import HUMAN, Attempt, Outcome, Slot, State
from request_forms.models import FieldKind
from request_forms.protection import read
from ticket_tasks.models import Outcome as TaskOutcome
from ticket_tasks.models import Task

from .date_filters import between_dates
from .local_days import local_day
from .reporting import (
    PAGE_SIZE,
    MonthlyReports,
    Table,
    _duration,
    _label,
    _LabelCount,
    _Middle,
    grouped_table,
)

REPORT_SLUGS = (
    "requests-form",
    "approval-steps",
    "approval-client",
    "approval-tasks",
    "approval-totals",
)

# Current display names, stable identities. A step key is unique within its form.
FORM = ("ticket__filled_form__template__name", "ticket__filled_form__template_id")
STEP = (*FORM, "slot__step__name", "slot__key")
CLIENT = ("ticket__client__name", "ticket__client__account_number", "ticket__client_id")
OUTCOMES = tuple(outcome.label for outcome in HUMAN)


class ApprovalReports(MonthlyReports):
    slugs = REPORT_SLUGS

    def _table(self, period, slug, page):
        # A one-off client approval has no source step. It neither makes a form eligible
        # nor contributes a decision to a ticket that also has a plan.
        tickets = self._tickets.exclude(category__preset="privacy")
        if slug in ("requests-form", "approval-tasks"):
            plan = Slot.objects.filter(ticket_id=OuterRef("pk"), step__isnull=False)
            planned = tickets.filter(Exists(plan), filled_form__isnull=False)
            if slug == "requests-form":
                return _raised(planned, period, page)
            return _tasks(planned, period, page, self.now)

        attempts = Attempt.objects.filter(
            ticket__in=tickets,
            slot__ticket_id=F("ticket_id"),
            slot__step__template_id=F("ticket__filled_form__template_id"),
        )
        if slug == "approval-steps":
            return _steps(attempts, period, page, self.now)
        decisions = attempts.filter(
            period.dates("end__created_at"), end__outcome__in=HUMAN, state=State.WAITING
        )
        if slug == "approval-client":
            return _clients(decisions, page)
        return _totals(decisions, page)


def _raised(tickets, period, page):
    columns = (
        "requests-form",
        "Tickets raised by form",
        "Tickets raised this month with an approval plan at intake. Each ticket counts once.",
        ("Ticket form", "Tickets"),
    )
    fields = ("filled_form__template__name", "filled_form__template_id")
    groups = (
        tickets.filter(period.dates("created_at"))
        .values(*fields)
        .annotate(amount=Count("pk"))
        .order_by("-amount", *fields)
    )

    def rows(data):
        for group in data:
            yield group[fields[0]], group["amount"]

    return grouped_table(columns, groups, rows, page, with_total=True)


def _step(group):
    return f"{group['slot__step__name']} ({group['slot__key']})"


def _steps(attempts, period, page, now):
    columns = (
        "approval-steps",
        "Approval steps",
        "Decisions, withdrawals and steps marked not needed count when recorded. "
        "Each request still waiting after its deadline counts as past due once, in the "
        "month of the deadline. Time runs from each request to its approval or decline, "
        "including closed hours.",
        (
            "Ticket form",
            "Step",
            *OUTCOMES,
            "Withdrawn",
            "Not needed",
            "Past due",
            "Median (h:mm:ss)",
            "Longest (h:mm:ss)",
        ),
    )
    ended = period.dates("end__created_at") & Q(state=State.WAITING)
    decided = ended & Q(end__outcome__in=HUMAN)
    withdrawn = ended & Q(end__outcome=Outcome.WITHDRAWN)
    skipped = period.dates("created_at") & Q(state=State.SKIPPED)
    overdue = (
        period.dates("due_at")
        & Q(state=State.WAITING, due_at__lt=now)
        & (Q(end__isnull=True) | Q(end__created_at__gt=F("due_at")))
    )
    # A late decision may belong to a different month from its deadline.
    groups = (
        attempts.filter(decided | withdrawn | skipped | overdue)
        .alias(elapsed=Case(When(decided, then=F("end__created_at") - F("asked_at"))))
        .values(*STEP)
        .annotate(
            **{outcome: Count("pk", filter=ended & Q(end__outcome=outcome)) for outcome in HUMAN},
            withdrawn=Count("pk", filter=withdrawn),
            skipped=Count("pk", filter=skipped),
            overdue=Count("pk", filter=overdue),
            lower=_Middle("elapsed"),
            upper=_Middle(F("elapsed").desc()),
            longest=Max("elapsed"),
        )
        .order_by(*STEP)
    )

    def rows(data):
        for group in data:
            yield (
                group[FORM[0]],
                _step(group),
                *(group[outcome] for outcome in HUMAN),
                group["withdrawn"],
                group["skipped"],
                group["overdue"],
                _duration(group["lower"], group["upper"]),
                _duration(group["longest"]),
            )

    return grouped_table(columns, groups, rows, page)


def _clients(decisions, page):
    columns = (
        "approval-client",
        "Decisions by client organization",
        "Each decision recorded this month counts separately, including a new decision "
        "after a step was asked again.",
        ("Ticket form", "Client organization", *OUTCOMES),
    )
    groups = (
        decisions.values(*FORM, *CLIENT)
        .annotate(
            **{outcome: Count("pk", filter=Q(end__outcome=outcome)) for outcome in HUMAN},
            names=_LabelCount(FORM[1], CLIENT[0]),
        )
        .order_by(*FORM, *CLIENT)
    )

    def rows(data):
        for group in data:
            client = _label("client", itemgetter(*CLIENT)(group), group["names"] > 1)
            yield group[FORM[0]], client, *(group[outcome] for outcome in HUMAN)

    return grouped_table(columns, groups, rows, page)


def _tasks(tickets, period, page, now):
    columns = (
        "approval-tasks",
        "Tasks by team",
        "Open tasks at the end of the month or at the time of reading, by task team. "
        "Done late counts tasks finished this month after their due date at the ticket’s lab. "
        "Cancellations do not count as completions.",
        ("Ticket form", "Team", "Open", "Done late"),
    )
    created = between_dates("created_at", end=period.end)
    finished = between_dates("finished_at", end=period.end)
    if period.current:
        created = Q(created_at__lte=now)
        finished = Q(finished_at__lte=now)
    opened = created & ~finished
    late = (
        finished
        & between_dates("finished_at", start=period.start)
        & Q(
            outcome=TaskOutcome.DONE,
            due_date__lt=local_day("finished_at", prefix="ticket__"),
        )
    )
    fields = (*FORM, "team__name", "team_id")
    groups = (
        Task.objects.filter(opened | late, ticket__in=tickets)
        .values(*fields)
        .annotate(open_count=Count("pk", filter=opened), late=Count("pk", filter=late))
        .order_by(*fields)
    )

    def rows(data):
        for group in data:
            yield group[FORM[0]], group["team__name"], group["open_count"], group["late"]

    return grouped_table(columns, groups, rows, page)


FIELD_LABEL = "ticket__filled_form__reporting_field__label"
FIELD_KEY = "ticket__filled_form__reporting_field__key"
ANSWER = "ticket__filled_form__values__value"
TOTAL_GROUP = (*STEP, FIELD_LABEL, FIELD_KEY, "end__outcome")


def _totals(decisions, page):
    columns = (
        "approval-totals",
        "Totals by outcome",
        "For each decision, the number field chosen at intake contributes its value at "
        "the time of the decision. Blank and patient information fields are excluded. "
        "A ticket can contribute to more than one decision.",
        ("Ticket form", "Step", "Number field", "Outcome", "Decisions", "Total"),
    )
    # Join only the pinned number on this very form and the exact row in the decision.
    # An authorized old answer can now be superseded. Never load a patient value.
    answers = decisions.filter(
        ticket__filled_form__reporting_field__template_id=F("ticket__filled_form__template_id"),
        ticket__filled_form__reporting_field__kind=FieldKind.NUMBER,
        ticket__filled_form__reporting_field__holds_patient_information=False,
        ticket__filled_form__values__field_id=F("ticket__filled_form__reporting_field_id"),
        ticket__filled_form__values__kind=FieldKind.NUMBER,
        ticket__filled_form__values__holds_patient_information=False,
        ticket__filled_form__values__value__isnull=False,
        end__answer_ids__contains=[F("ticket__filled_form__values__pk")],
    ).order_by(*TOTAL_GROUP)

    # Values may be encrypted. Rank matching groups before projecting answers so only
    # the requested page crosses into Python. A CSV streams all groups in the same order.
    if page is not None:
        count = answers.order_by().values(*TOTAL_GROUP).distinct().count()
        if not count:
            return Table(*columns, (), group_count=0)
        if (page - 1) * PAGE_SIZE >= count:
            page = 1
        answers = answers.alias(group_number=Window(DenseRank(), order_by=TOTAL_GROUP)).filter(
            group_number__gt=(page - 1) * PAGE_SIZE, group_number__lte=page * PAGE_SIZE
        )
    data = answers.values(*TOTAL_GROUP, ANSWER).iterator()
    rows = _total_rows(data)
    if page is None:
        return Table(*columns, rows)
    return Table(*columns, tuple(rows), group_count=count, page=page)


def _total_rows(data):
    for _, answers in groupby(data, itemgetter(*TOTAL_GROUP)):
        count, total = 0, Decimal(0)
        with localcontext() as context:
            for answer in answers:
                count += 1
                number = Decimal(read(answer[ANSWER]))
                # Leave room for every place and one carry, including old values that
                # exceed the current input limits.
                places = max(total.adjusted(), number.adjusted()) - min(
                    total.as_tuple().exponent, number.as_tuple().exponent
                )
                context.prec = max(context.prec, places + 2)
                total += number
        yield (
            answer[FORM[0]],
            _step(answer),
            f"{answer[FIELD_LABEL]} ({answer[FIELD_KEY]})",
            Outcome(answer["end__outcome"]).label,
            count,
            total,
        )
