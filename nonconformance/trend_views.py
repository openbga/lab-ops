"""Staff pages of trends in the nonconformance module: the Trends list (a Quality tab), a trend's
page with its CAPA decision, and the trend rules with their forms.

As on the CAPA pages (capa_views), every view starts from nonconformance.trends' reads (staff
only; 404 while the module is off) and every change goes through its services, which check the
role, the record's state and its revision again under lock. A page and its forms are drawn from
one reading; each form posts the revision of the rule or trend the page showed, and a refused save
shows the service's message with the input kept. What a person types is kept across a session
limit under a key naming the form and the record ("trend-12-decision", "trend-rule-3-edit"). Every
staff role reads rules and trends; a supervisor writes rules and records decisions.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from accounts import kept
from core.concurrency import one_reading, reading_account
from core.lists import list_response
from desk.permissions import is_supervisor

from . import capa_selectors, trends
from .capa_views import _capa_number, _capa_url, _page, _unknown
from .forms import NO_PATIENT_DATA
from .models import TicketKind
from .trend_forms import (
    SHOW_DECIDED,
    SHOW_WAITING,
    OpenCapaForm,
    RetireRuleForm,
    TicketRuleForm,
    TrendDecisionForm,
    TrendFilter,
    TrendRuleChangeForm,
    TrendRuleForm,
)
from .views import _drawn_in_reading, _errors, _form_response, _still_staff

LIST_TITLE = "Trends"
RULES_TITLE = "Trend rules"
TEMPLATE = "nonconformance/trend_form.html"
# The records' numbers the offered problem statement lists; the rest are on the trend's page.
PROBLEM_NUMBERS = 50


def _key(*parts):
    """The key what a session limit keeps of a form is kept under (accounts.kept): the form and
    the record it belongs to, by id. No record content."""
    return "-".join(["trend", *(str(part) for part in parts)])


def _list_url():
    return reverse("nonconformance:trend-list")


def _rules_url():
    return reverse("nonconformance:trend-rules")


def _trend_url(trend):
    return reverse("nonconformance:trend-detail", args=[trend.pk])


def _trend_or_404(user, pk):
    trend = (
        trends.staff_trends(user)
        .select_related("rule", "raised_by", "decided_by", "capa")
        .filter(pk=pk)
        .first()
    )
    if trend is None:
        raise Http404("No such trend.")
    return trend


def _rule_or_404(user, pk):
    rule = trends.staff_rules(user).select_related("created_by", "retired_by").filter(pk=pk).first()
    if rule is None:
        raise Http404("No such trend rule.")
    return rule


def _reached_message(reached):
    if not reached:
        return ""
    if len(reached) == 1:
        return f" It reached {reached[0].number}, which waits for a CAPA decision."
    return f" It reached {len(reached)} trends, which wait for a CAPA decision."


# ------------------------------------------------------------------------------ the list

TREND_COLUMNS = {
    "number": "pk",
    "rule": "rule_name",
    "count": "visible_count",
    "reached_at": "reached_at",
    "decision": "decision",
}


def _refine(queryset, cleaned):
    show = cleaned.get("show") or SHOW_WAITING
    if show == SHOW_WAITING:
        return trends.waiting(queryset)
    if show == SHOW_DECIDED:
        return queryset.exclude(decision="")
    return queryset


def trend_list_query(user):
    """Shared by the list and the Quality work dashboard."""
    return {
        "queryset": trends.staff_trends(user).select_related("capa", "rule"),
        "form_class": TrendFilter,
        "search_fields": ("number", "rule_name", "group_area", "ticket_group"),
        "filter_fields": {"decision": "decision", "rule": "rule_id"},
        "refine": _refine,
    }


@login_required
def trend_list(request):
    user = request.user
    return list_response(
        request,
        **trend_list_query(user),
        columns=TREND_COLUMNS,
        default_sort="-reached_at",
        template="nonconformance/trend_list.html",
        title=LIST_TITLE,
        inline=("show",),
        more=("decision", "rule"),
        placeholder="Number, rule, area, category or organization",
        extra={
            "has_any": trends.staff_trends(user).exists(),
            "rule_count": trends.staff_rules(user).filter(retired_at__isnull=True).count(),
        },
    )


# ------------------------------------------------------------------------------ a trend


@login_required
def trend_detail(request, pk):
    """A trend's page, drawn in one reading with the account read in it: the trend, the records it
    counted, its decision and what the reader may do."""
    with one_reading():
        reading_account(request)
        user = request.user
        trend = _trend_or_404(user, pk)
        records = list(
            trends.counted_tickets(user, trend)
            if trend.counts_tickets
            else trends.counted_records(trend).select_related("owner")
        )
        supervisor = is_supervisor(user)
        response = _page(
            request,
            "nonconformance/trend_detail.html",
            {
                "page_title": f"{trend.number} {trend.rule_name}",
                "trend": trend,
                "records": records,
                "sources": trends.describe_rule(trend.rule),
                "can_decide": supervisor and trend.is_waiting,
                "is_supervisor": supervisor,
            },
        )
    return response


def _problem(trend, records):
    """The problem statement offered when a CAPA is opened for `trend`: what was reached and the
    records' numbers, never their text."""
    if trend.counts_tickets:
        # A CAPA stays readable even when a ticket later becomes restricted.
        kind = "complaints" if trend.rule.ticket_kind == TicketKind.COMPLAINT else "tickets"
        return f"Review the pattern of recurring {kind}."
    shown = [record.number for record in records[:PROBLEM_NUMBERS]]
    numbers = ", ".join(shown)
    if len(records) > len(shown):
        numbers += f" and {len(records) - len(shown)} more, listed on the trend"
    group = "" if trend.grouping == "all" else f" in {trend.group_label}"
    until = timezone.localdate(trend.reached_at, trends.laboratory_zone())
    return (
        f"Trend {trend.number}: {trend.count} nonconformances{group} from "
        f"{trend.counted_from:%Y-%m-%d} to {until:%Y-%m-%d}, at or above the threshold of "
        f"{trend.threshold} in {trend.period_days} days set by the trend rule "
        f'"{trend.rule_name}". Counted: {numbers}.'
    )


def _initial(user, trend):
    initial = {"expected_revision": trend.revision}
    if trend.counts_tickets:
        ids = trends.counted_tickets(user, trend).values_list("pk", flat=True)
        initial["reading"] = trends.ticket_reading(ids)
    return initial


def _decision_form(request, trend, form, *, title, submit_label, apply, success, keep, notes):
    supervisor = is_supervisor(request.user)

    def drawn():
        current = _trend_or_404(request.user, trend.pk) if request.method == "POST" else trend
        return {
            "trend": current,
            "cancel_url": _trend_url(trend),
            "crumbs": [
                (LIST_TITLE, _list_url()),
                (trend.number, _trend_url(trend)),
                (title, None),
            ],
        }

    if trend.counts_tickets:
        notes = (
            "Your decision applies to the whole trend. All staff can read the CAPA. "
            "Leave out ticket numbers, patient identifiers and private ticket details.",
            *(note for note in notes if note != NO_PATIENT_DATA),
        )
    return _form_response(
        request,
        trend,
        form,
        title=title,
        submit_label=submit_label,
        apply=apply,
        success=success,
        notes=notes,
        template=TEMPLATE,
        extra=drawn,
        unavailable="" if trend.is_waiting else trends.DECIDED,
        allowed=supervisor,
        refusal=trends.DECIDER,
        keep=keep,
        url=_trend_url(trend),
        stale=trends.TREND_STALE,
    )


@login_required
@_drawn_in_reading
def trend_capa(request, pk):
    """Start a CAPA for a trend waiting for its decision (a supervisor)."""
    user = request.user
    trend = _trend_or_404(user, pk)
    records = [] if trend.counts_tickets else list(trends.counted_records(trend))
    title = (
        trend.rule_name if trend.counts_tickets else f"{trend.rule_name}: {trend.group_label}"[:160]
    )
    form = OpenCapaForm(
        request.POST or None,
        initial={
            **_initial(user, trend),
            "title": title,
            "problem": _problem(trend, records),
        },
    )

    def apply(data):
        capa = trends.open_capa(actor=user, trend=trend, **data)
        return _capa_url(capa)

    return _decision_form(
        request,
        trend,
        form,
        title="Start a CAPA",
        submit_label="Start a CAPA",
        apply=apply,
        success="CAPA opened for this trend.",
        keep=_key(trend.pk, "capa"),
        notes=(NO_PATIENT_DATA, f"The CAPA is opened for a trend and {trend.number} records it."),
    )


@login_required
@_drawn_in_reading
def trend_decision(request, pk):
    """Link a trend waiting for its decision to an open CAPA, or record that no CAPA is needed (a
    supervisor)."""
    user = request.user
    trend = _trend_or_404(user, pk)
    form = TrendDecisionForm(request.POST or None, initial=_initial(user, trend))

    def apply(data):
        revision = data["expected_revision"]
        if data["decision"] == TrendDecisionForm.NO_CAPA:
            trends.record_no_capa(
                actor=user,
                trend=trend,
                expected_revision=revision,
                reading=data["reading"],
                note=data["note"],
            )
            return None
        number = _capa_number(data["number"])
        capa = capa_selectors.staff_capas(user).filter(number=number).first() if number else None
        if capa is None:
            raise _unknown(
                request, trend, "number", "No CAPA with that number.", trends.TREND_STALE
            )
        trends.link_capa(
            actor=user,
            trend=trend,
            expected_revision=revision,
            reading=data["reading"],
            capa=capa,
            reason=data["note"],
        )
        return None

    return _decision_form(
        request,
        trend,
        form,
        title="Record the CAPA decision",
        submit_label="Record decision",
        apply=apply,
        success="CAPA decision recorded.",
        keep=_key(trend.pk, "decision"),
        notes=(
            "Link the open CAPA that answers this trend, or say why no CAPA is needed. To open a "
            "new CAPA, use Start a CAPA instead. The decision is recorded once.",
        ),
    )


# ------------------------------------------------------------------------------ the rules


@login_required
def trend_rules(request):
    """Every trend rule, those in use first; every staff role reads them, a supervisor writes
    them."""
    with one_reading():
        reading_account(request)
        user = request.user
        rules = list(
            trends.staff_rules(user)
            .select_related("created_by", "retired_by")
            .order_by("retired_at", "name", "pk")
        )
        waiting = dict.fromkeys((rule.pk for rule in rules), 0)
        for rule_id in trends.waiting(trends.staff_trends(user)).values_list("rule_id", flat=True):
            waiting[rule_id] = waiting.get(rule_id, 0) + 1
        for rule in rules:
            rule.waiting_count = waiting.get(rule.pk, 0)
            rule.described = trends.describe_rule(rule)
        keeper = is_supervisor(user)
        response = _page(
            request,
            "nonconformance/trend_rules.html",
            {
                "page_title": RULES_TITLE,
                "active": [rule for rule in rules if not rule.is_retired],
                "retired": [rule for rule in rules if rule.is_retired],
                "can_keep": keeper,
                "empty_body": (
                    "Write a rule for each pattern your laboratory watches for, such as three "
                    "labelling errors in one area within 30 days."
                    if keeper
                    else "A supervisor writes the laboratory's trend rules."
                ),
                "crumbs": [(LIST_TITLE, _list_url()), (RULES_TITLE, None)],
            },
        )
    return response


@login_required
@_drawn_in_reading
def trend_rule_create(request):
    user = request.user
    trends.staff_rules(user)  # staff only; 404 while the module is off
    if not is_supervisor(user):  # the service checks again under its locks
        raise PermissionDenied(trends.KEEPER)
    tickets = request.GET.get("tickets") == "1"
    title = "New ticket rule" if tickets else "New trend rule"
    form_class = TicketRuleForm if tickets else TrendRuleForm
    form = form_class(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            _rule, reached = trends.create_rule(actor=user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied as exc:
            if not _still_staff(user):
                raise
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Trend rule saved." + _reached_message(reached))
            return redirect(_list_url() if reached else _rules_url())
    contents = kept.prepare(request, form, _key("rule", "tickets" if tickets else "new"))
    return _page(
        request,
        "nonconformance/trend_rule_form.html",
        {
            "page_title": title,
            "tickets": tickets,
            "form": form,
            "kept": contents,
            "submit_label": "Save rule",
            "cancel_url": _rules_url(),
            "crumbs": [
                (LIST_TITLE, _list_url()),
                (RULES_TITLE, _rules_url()),
                (title, None),
            ],
        },
    )


def _rule_form(request, rule, form, *, title, submit_label, apply, success, keep, notes, **kwargs):
    def drawn():
        return {
            "rule": rule,
            "sources": trends.describe_rule(rule),
            "cancel_url": _rules_url(),
            "crumbs": [(LIST_TITLE, _list_url()), (RULES_TITLE, _rules_url()), (title, None)],
        }

    return _form_response(
        request,
        rule,
        form,
        title=title,
        submit_label=submit_label,
        apply=apply,
        success=success,
        notes=notes,
        template=TEMPLATE,
        extra=drawn,
        unavailable=trends.RETIRED if rule.is_retired else "",
        allowed=is_supervisor(request.user),
        refusal=trends.KEEPER,
        keep=keep,
        url=_rules_url(),
        stale=trends.RULE_STALE,
        **kwargs,
    )


@login_required
@_drawn_in_reading
def trend_rule_edit(request, pk):
    user = request.user
    rule = _rule_or_404(user, pk)
    form = TrendRuleChangeForm(
        request.POST or None,
        initial={
            "expected_revision": rule.revision,
            "name": rule.name,
            "period_days": rule.period_days,
            "threshold": rule.threshold,
        },
    )
    reached = []

    def apply(data):
        _rule, found = trends.change_rule(actor=user, rule=rule, **data)
        reached.extend(found)
        return _list_url() if found else None

    response = _rule_form(
        request,
        rule,
        form,
        title="Change trend rule",
        submit_label="Save changes",
        apply=apply,
        success="Trend rule changed.",
        keep=_key("rule", rule.pk, "edit"),
        notes=(
            "What the rule counts stays as written. Trends it has reached keep the rule as it "
            "stood then. The rule is counted again when you save.",
        ),
    )
    if reached:
        messages.info(request, _reached_message(reached).strip())
    return response


@login_required
@_drawn_in_reading
def trend_rule_retire(request, pk):
    user = request.user
    rule = _rule_or_404(user, pk)
    form = RetireRuleForm(request.POST or None, initial={"expected_revision": rule.revision})

    def apply(data):
        trends.retire_rule(actor=user, rule=rule, **data)

    return _rule_form(
        request,
        rule,
        form,
        title="Retire trend rule",
        submit_label="Retire rule",
        apply=apply,
        success="Trend rule retired.",
        keep=_key("rule", rule.pk, "retire"),
        notes=(
            "A retired rule counts no more and cannot be used again. The trends it reached stay, "
            "and one waiting for a decision still waits.",
        ),
        destructive=True,
    )
