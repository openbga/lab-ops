"""Work due in the current staff scope, and the laboratory reminder schedule."""

import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading
from core.grids import GridRequest, active_filters, chosen_query, shown
from core.lab_profile_views import _service_errors
from core.lists import toolbar_context
from teams.models import Team

from . import policy, sources
from .forms import ReminderForm, ViewState, WorkFilters

DATE_SORT = {"date": "deadline"}
SAFE_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,79}")


def _scope_choice(params):
    team = params.get("team", "")
    scope = params.get("scope", "")
    if (
        scope not in {"", "oversight"}
        or team
        and not re.fullmatch(r"[1-9][0-9]{0,18}", team)
        or team
        and scope
        or any(len(params.getlist(name)) > 1 for name in ("team", "scope"))
    ):
        raise ValueError("Choose one Due view.")
    return Team(pk=int(team)) if team else None, scope == "oversight"


def _scope_url(view, *, team=None, supervising=False):
    if team:
        return f"{view}?team={team.pk}"
    if supervising:
        return f"{view}?scope=oversight"
    return view


def _rows(scope, source_map, grid, filters):
    if not filters.is_valid():
        return []
    kind = filters.cleaned_data["kind"]
    selected = [source_map[kind]] if kind else list(source_map.values())
    if not selected:
        return []
    rows = sources.combine(scope, selected, overdue=filters.cleaned_data["overdue"] == "1")
    direction = "-" if grid.sort == "-date" else ""
    return rows.order_by("-late", f"{direction}deadline", f"{direction}moment", "kind", "identity")


def _display(row, source):
    # User-entered references are shown only when they have the shape of a compact identifier.
    number = row["number"] or ""
    return {
        **row,
        "number": number if SAFE_REFERENCE.fullmatch(number) else row["identity"],
        "label": source.label,
        "date_label": source.date_label,
        "url": source.url(row["identity"], row["destination"]),
    }


@login_required
@never_cache
@require_safe
def work(request):
    try:
        team, supervising = _scope_choice(request.GET)
        grid = GridRequest.parse(request.GET, DATE_SORT, "date")
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    with one_reading():
        scope = sources.scope_for(request.user, team=team, supervising=supervising)
        source_map = sources.filter_choices(scope)
        filters = WorkFilters(request.GET, sources=source_map.values())
        rows = _rows(scope, source_map, grid, filters)
        if filters.is_valid():
            shown(request, grid)
        page = Paginator(rows, grid.per_page).get_page(grid.page_number)
        page.object_list = [_display(row, source_map[row["kind"]]) for row in page]
        return _work_page(request, scope, grid, filters, page)


def _work_page(request, scope, grid, filters, page):
    view = reverse("due:work")
    clear_url = _scope_url(view, team=scope.team, supervising=scope.supervising)
    views = [{"label": "My work", "url": view}]
    if "supervisor" in scope.roles:
        views.append({"label": "Oversight", "url": _scope_url(view, supervising=True)})
    views.extend(
        {"label": team.name, "url": _scope_url(view, team=team)}
        for team in sources.teams_for(scope.user, scope.roles)
    )
    chips = active_filters(request, filters)
    chosen = chosen_query(request)
    carry = {name: chosen[name] for name in ViewState.base_fields if chosen.get(name)}
    state = ViewState(initial=carry)
    overdue_url = ""
    if filters.is_valid() and not filters.cleaned_data["overdue"]:
        query = {**carry, "overdue": "1"}
        if kind := filters.cleaned_data["kind"]:
            query["kind"] = kind
        overdue_url = reverse("due:work", query=query)
    return render(
        request,
        "due/work.html",
        {
            "page_title": "Due",
            "scope_title": scope.team.name
            if scope.team
            else ("Oversight" if scope.supervising else "My work"),
            "views": views,
            "overdue_url": overdue_url,
            "clear_url": clear_url,
            "show_settings": "admin" in scope.roles and policy.can_manage(scope.user),
            "filter_form": filters,
            "active_filters": chips,
            "carried_fields": [state[name] for name in carry],
            "sort": grid.sort,
            "page_obj": page,
            "items": page.object_list,
            "total": page.paginator.count,
            **toolbar_context(filters, chips, inline=("kind", "overdue")),
        },
    )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def reminders(request):
    current = policy.current_policy(request.user)
    form = ReminderForm(request.POST if request.method == "POST" else None, current=current)
    if form.is_valid():
        try:
            changed = policy.update_policy(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _service_errors(form, exc)
            current = policy.current_policy(request.user)
        else:
            if changed:
                messages.success(request, "Reminder settings saved.")
            else:
                messages.info(request, "No changes to save.")
            return redirect("due:work")
    return render(
        request,
        "due/reminders.html",
        {
            "page_title": "Reminders",
            "form": form,
            "current": current,
            "cancel_url": reverse("due:work"),
        },
    )
