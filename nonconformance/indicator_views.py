"""Supervisor register, deployment-calendar readings and period reviews."""

from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from accounts import kept
from core import history
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from desk.report_forms import ReportMonthForm, month_key

from . import indicators
from .indicator_forms import (
    EditIndicatorForm,
    IndicatorFilter,
    NewIndicatorForm,
    RetireIndicatorForm,
    ReviewForm,
    ValueForm,
)
from .indicator_models import PERCENTAGES, Measure
from .indicator_periods import period_for, this_month
from .indicator_readings import readings
from .views import _drawn_in_reading, _errors, _form_response

LIST_TITLE = "Quality indicators"
FORM_TEMPLATE = "nonconformance/indicator_form.html"


def _detail_url(indicator, start=None):
    return reverse(
        "nonconformance:indicator-detail",
        args=[indicator.pk],
        query={"period": month_key(start)} if start else None,
    )


def _crumbs(title, indicator=None, url=None):
    trail = [(LIST_TITLE, reverse("nonconformance:indicator-list"))]
    if indicator:
        trail.append((indicator.number, url))
    return [*trail, (title, None)]


def _indicator(user, pk):
    rows = indicators.visible_indicators(user).select_related("owner", "problem_reason__category")
    return get_object_or_404(rows, pk=pk)


@login_required
@require_GET
def indicator_list(request):
    def refine(rows, data):
        if data["status"] != "any":
            rows = rows.filter(retired_at__isnull=data["status"] != "retired")
        if data["assignment"] == "mine":
            rows = rows.filter(owner=user)
        if query := data["q"]:
            number = whole_number(query.upper().removeprefix("QI-"))
            rows = rows.filter(Q(name__icontains=query) | Q(pk=number))
        return rows

    with one_reading():
        user = reading_account(request)
        rows = indicators.visible_indicators(user).select_related("owner")
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "pk",
                "name": "name",
                "measure": "measure",
                "owner": "owner__username",
                "review_months": "review_months",
                "starts_on": "starts_on",
            },
            default_sort="name",
            form_class=IndicatorFilter,
            search_fields=(),
            filter_fields={},
            refine=refine,
            title=LIST_TITLE,
            template="nonconformance/indicator_list.html",
            inline=("status", "assignment"),
            placeholder="Name or number",
            extra={
                "create_url": reverse("nonconformance:indicator-create"),
                "has_any": rows.exists(),
                "percentages": PERCENTAGES,
            },
        )


def _month(raw, current):
    form = ReportMonthForm({"month": raw}, today=current)
    if not form.is_valid():
        raise Http404
    return form.cleaned_data["month"]


def _period(indicator, month):
    try:
        return period_for(indicator, month)
    except ValueError as exc:
        raise Http404 from exc


def _selected_period(request, indicator, current):
    if "period" in request.GET:
        if len(request.GET.getlist("period")) != 1:
            raise Http404
        month = _month(request.GET["period"], current)
        period = _period(indicator, month)
        if period.start != month:
            raise Http404
        return period
    latest = _period(indicator, indicator.ends_on or current)
    if not latest.complete(current) and latest.previous_start:
        return _period(indicator, latest.previous_start)
    return latest


def _period_context(user, indicator, period, now):
    """Show the same figures and warnings on the detail page and the decision form."""
    current = this_month(now)
    review = (
        indicator.reviews.select_related("recorded_by").filter(period_start=period.start).first()
    )
    rows = readings(user, indicator, period, now=now)
    manual = indicator.measure == Measure.MANUAL
    return {
        "period": period,
        "current": current,
        "complete": period.complete(current),
        "review": review,
        "rows": rows,
        "manual": manual,
        "percentage": indicator.measure in PERCENTAGES,
        "missing": manual and any(row.month < current and not row.manual for row in rows),
        "changed": review
        and any(row.manual and row.manual.recorded_at > review.recorded_at for row in rows),
    }


@login_required
@require_GET
def indicator_detail(request, pk):
    with one_reading():
        user = reading_account(request)
        indicator = _indicator(user, pk)
        now = timezone.now()
        current = this_month(now)
        period = _selected_period(request, indicator, current)
        following = period.next_start
        return render(
            request,
            "nonconformance/indicator_detail.html",
            {
                "indicator": indicator,
                "page_title": indicator.number,
                **_period_context(user, indicator, period, now),
                "today": timezone.localdate(now, timezone.get_default_timezone()),
                "previous_url": _detail_url(indicator, period.previous_start)
                if period.previous_start
                else "",
                "next_url": _detail_url(indicator, following)
                if following and following <= current
                else "",
                "owner_available": indicators.owners().filter(pk=indicator.owner_id).exists(),
                "history": history.read_history(user, "indicator", pk),
                "toc": [
                    ("details-heading", "Indicator details"),
                    ("values-heading", "Monthly values"),
                    ("review-heading", "Review"),
                    ("history-heading", "History"),
                ],
            },
        )


@login_required
@require_http_methods(["GET", "POST"])
@_drawn_in_reading
def indicator_create(request):
    indicators.visible_indicators(request.user)
    form = NewIndicatorForm(
        request.POST if request.method == "POST" else None,
        initial={"starts_on": month_key(this_month()), "owner": request.user.pk},
    )
    if form.is_valid():
        try:
            indicator = indicators.create_indicator(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Indicator created.")
            return redirect(_detail_url(indicator))
    title = "New indicator"
    return render(
        request,
        FORM_TEMPLATE,
        {
            "page_title": title,
            "submit_label": "Create indicator",
            "form": form,
            "kept": kept.prepare(request, form, "indicator-new"),
            "cancel_url": reverse("nonconformance:indicator-list"),
            "crumbs": _crumbs(title),
        },
    )


def _change(
    request,
    indicator,
    form,
    *,
    title,
    save,
    success,
    submit=None,
    period=None,
    month=None,
    destructive=False,
):
    url = _detail_url(indicator, period.start if period else None)
    key = f"indicator-{indicator.pk}-{request.resolver_match.url_name}"
    if period:
        key += f"-{month_key(month or period.start)}"

    def apply(data):
        save(actor=request.user, indicator=indicator, **data)

    def drawn():
        # The shared form helper can redraw after a service refusal. Check access again
        # before including the latest indicator or any figures on that response.
        record = _indicator(request.user, indicator.pk) if request.method == "POST" else indicator
        context = {
            "indicator": record,
            "month": month,
            "cancel_url": url,
            "crumbs": _crumbs(title, record, url),
        }
        if period and not month:
            context.update(_period_context(request.user, record, period, timezone.now()))
        return context

    return _form_response(
        request,
        indicator,
        form,
        title=title,
        submit_label=submit or title,
        apply=apply,
        success=success,
        template=FORM_TEMPLATE,
        extra=drawn,
        destructive=destructive,
        unavailable=indicators.RETIRED if indicator.retired_at and not period else "",
        stale=indicators.STALE,
        keep=key,
        url=url,
    )


@login_required
@require_http_methods(["GET", "POST"])
@_drawn_in_reading
def indicator_edit(request, pk):
    indicator = _indicator(request.user, pk)
    form = EditIndicatorForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_revision": indicator.revision,
            "name": indicator.name,
            "definition": indicator.definition,
            "owner": indicator.owner_id,
        },
    )
    return _change(
        request,
        indicator,
        form,
        title="Edit indicator",
        submit="Save changes",
        save=indicators.update_indicator,
        success="Indicator updated.",
    )


@login_required
@require_http_methods(["GET", "POST"])
@_drawn_in_reading
def indicator_retire(request, pk):
    indicator = _indicator(request.user, pk)
    form = RetireIndicatorForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_revision": indicator.revision},
    )
    return _change(
        request,
        indicator,
        form,
        title="Retire indicator",
        save=indicators.retire_indicator,
        success="Indicator retired.",
        destructive=True,
    )


@login_required
@require_http_methods(["GET", "POST"])
@_drawn_in_reading
def indicator_value(request, pk, month):
    indicator = _indicator(request.user, pk)
    current = this_month()
    month = _month(month, current)
    if indicator.measure != Measure.MANUAL or month >= current:
        raise Http404
    period = _period(indicator, month)
    entry = indicator.values.filter(month=month).first()
    form = ValueForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_revision": indicator.revision,
            "value": entry.value if entry else None,
            "note": entry.note if entry else "",
        },
        correcting=bool(entry),
        unit=indicator.unit,
    )
    return _change(
        request,
        indicator,
        form,
        title="Correct value" if entry else "Record value",
        save=partial(indicators.record_value, month=month),
        month=month,
        period=period,
        success="Value corrected." if entry else "Value recorded.",
    )


@login_required
@require_http_methods(["GET", "POST"])
@_drawn_in_reading
def indicator_review(request, pk, month):
    indicator = _indicator(request.user, pk)
    current = this_month()
    start = _month(month, current)
    period = _period(indicator, start)
    if period.start != start or not period.complete(current):
        raise Http404
    review = indicator.reviews.filter(period_start=start).first()
    form = ReviewForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_revision": indicator.revision,
            "action": review.action if review else "",
        },
        correcting=bool(review),
    )
    return _change(
        request,
        indicator,
        form,
        title="Correct review" if review else "Record review",
        save=partial(indicators.record_review, period_start=start),
        period=period,
        success="Review corrected." if review else "Review recorded.",
    )
