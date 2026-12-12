"""The review register and its three individual, attributable decisions."""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading
from core.grids import GridRequest, active_filters, chosen_query, shown
from core.lists import return_list_params, toolbar_context

from . import catalog, services, workspace
from .forms import DecisionForm, PeriodForm, ReviewFilter


def schedule(actor):
    """Extra context for administrators on the staff retention statement page."""
    try:
        actor = services.require_admin(actor)
    except PermissionDenied:
        return {}
    periods = services.current_periods()
    return {
        "can_manage_periods": services.can_manage_periods(actor),
        "schedule": [(key, label, periods.get(key)) for key, label in catalog.CATEGORIES.items()],
    }


def _chips(request, form):
    # "All records" widens this list. Only "Past period" is the default.
    chips = [
        chip for chip in active_filters(request, form) if chip["name"] not in ("category", "mode")
    ]
    mode = form.cleaned_data["mode"]
    if mode != "due":
        query = chosen_query(request)
        query.pop("mode", None)
        query.pop("page", None)
        field = form.fields["mode"]
        chips.append(
            {
                "name": "mode",
                "label": field.label,
                "value": dict(field.choices)[mode],
                "remove_url": "?" + query.urlencode(),
            }
        )
    return chips


@transaction.non_atomic_requests
@login_required
@never_cache
@require_safe
def review(request):
    with one_reading():
        data = request.GET.copy()
        data.setdefault("category", "tickets")
        data["mode"] = data.get("mode") or "due"
        category = data["category"]
        sources = catalog.sources_for(request.user, category)
        try:
            grid = GridRequest.parse(data, {"retained_on"}, "retained_on")
        except ValueError as exc:
            return HttpResponseBadRequest(str(exc))
        data["q"] = grid.query
        form = ReviewFilter(data, sources=sources)
        results, chips = None, []
        if form.is_valid():
            shown(request, grid)
            chips = _chips(request, form)
            results = workspace.review(
                request.user,
                category=category,
                source=form.cleaned_data["source"],
                mode=form.cleaned_data["mode"],
                q=grid.query,
                page=grid.page_number,
                sort=grid.sort,
                per_page=grid.per_page,
            )
        elif "source" in form.errors:
            raise Http404
        chosen = chosen_query(request)
        carried = {
            key: value for key, value in chosen.items() if key in form.fields or key == "page"
        }
        return render(
            request,
            "retention/review.html",
            {
                "page_title": "Retention review",
                "category": category,
                "label": catalog.CATEGORIES[category],
                "can_manage_periods": services.can_manage_periods(request.user),
                "results": results,
                "period": results.period if results else services.period_for(category),
                "no_results_title": "No records on hold match these filters"
                if data["mode"] == "held"
                else "",
                "filter_form": form,
                "active_filters": chips,
                "q": grid.query,
                "sort": grid.sort,
                "clear_url": reverse("retention:review", query={"category": category}),
                "list_query": urlencode(carried),
                **toolbar_context(
                    form, chips, inline=("source", "mode"), placeholder="Exact reference or ID"
                ),
            },
        )


def _review_url(request, category):
    params = return_list_params(request, ReviewFilter)
    params["category"] = category
    return reverse("retention:review", query=params)


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def period(request, category):
    if not services.can_manage_periods(request.user):
        raise PermissionDenied
    if category not in catalog.CATEGORIES:
        raise Http404
    cancel_url = (
        _review_url(request, category) if "list" in request.GET else reverse("record-retention")
    )
    form = PeriodForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            services.change_period(actor=request.user, category=category, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Review period updated.")
            return redirect(cancel_url)
    with one_reading():
        if not services.can_manage_periods(request.user):
            raise PermissionDenied
        history = list(services.period_history(category).reverse())
        current = history[-1] if history else None
        form.initial.update(
            expected_revision=current.revision if current else 0,
            amount=current.amount if current else None,
            unit=current.unit if current else "",
        )
        return render(
            request,
            "retention/decision.html",
            {
                "page_title": "Set review period",
                "form": form,
                "label": catalog.CATEGORIES[category],
                "current": current,
                "history": history,
                "cancel_url": cancel_url,
            },
        )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def hold(request, source, record_id, held):
    form = DecisionForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            change = services.change_hold(
                actor=request.user,
                source=source,
                record_id=record_id,
                held=held,
                **form.cleaned_data,
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Hold placed." if held else "Hold released.")
            return redirect(_review_url(request, catalog.catalog()[change.source].category))
    with one_reading():
        item = workspace.item(request.user, source, record_id)
        history = list(services.hold_history(source, item.record_id).reverse())
        form.initial["expected_revision"] = history[-1].revision if history else 0
        return render(
            request,
            "retention/decision.html",
            {
                "page_title": "Place hold" if held else "Release hold",
                "form": form,
                "item": item,
                "history": history,
                "unavailable": item.held == held,
                "cancel_url": _review_url(request, item.source.category),
            },
        )
