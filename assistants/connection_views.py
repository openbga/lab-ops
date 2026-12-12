"""People may always end their own connections. Administrators can also end others'."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts import confirmation
from accounts.acting import hold_actor
from accounts.roles import require_role
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.grids import GridRequest, active_filters, shown
from core.lists import narrow

from . import base
from .connection_forms import EndConnectionForm
from .models import Connection, DeskAction


def _allowed(user, admin):
    if not user or not user.is_active:
        raise PermissionDenied
    if admin:
        require_role(user, "admin")
        return Connection.objects.all()
    return Connection.objects.filter(user=user)


def _ticket_actions(connection):
    return [action.label for action in DeskAction if action in connection.tools]


def _list(request, *, admin):
    columns = {"assistant": "client_name", "approved": "approved_at", "used": "last_used_at"}
    search = ["client_name"]
    if admin:
        columns["account"] = "user__username"
        search.append("user__username")
    try:
        grid = GridRequest.parse(request.GET, columns, "-approved")
    except ValueError:
        return HttpResponseBadRequest("Choose a valid sort order and page size.")
    form = SearchFilter(request.GET)
    with one_reading():
        rows = _allowed(reading_account(request), admin)
        if form.is_valid():
            rows = narrow(rows, form.cleaned_data, search_fields=search)
            shown(request, grid)
        else:
            rows = rows.none()
        page = grid.page(rows.select_related("user") if admin else rows, columns)
        policy = base.current_policy()
        now = timezone.now()
        for row in page:
            row.ticket_actions = _ticket_actions(row)
            row.until = row.ended_at or base.live_until(row, policy)
            row.open = row.ended_at is None and row.until > now
    return render(
        request,
        "assistants/connections.html",
        {
            "page_title": "All assistant connections" if admin else "Assistant connections",
            "admin": admin,
            "grid": "assistants.all" if admin else "assistants.mine",
            "page_obj": page,
            "filter_form": form,
            "q": grid.query,
            "sort": grid.sort,
            "per_page": grid.per_page,
            "active_filters": active_filters(request, form),
            "placeholder": "Assistant or username" if admin else "Assistant name",
        },
    )


@transaction.non_atomic_requests
@login_required
@require_GET
def connections(request):
    return _list(request, admin=False)


@transaction.non_atomic_requests
@login_required
@require_GET
def all_connections(request):
    return _list(request, admin=True)


@transaction.atomic
def _end(request, pk, *, admin, reason):
    actor = hold_actor(request.user)
    rows = _allowed(actor, admin)
    policy = base.hold_policy()
    row = get_object_or_404(rows.select_for_update(), pk=pk)
    if row.ended_at or base.live_until(row, policy) <= timezone.now():
        messages.info(request, "This connection has already ended.")
    else:
        if admin and not confirmation.current(request):
            raise PermissionDenied
        base.end(row, actor=actor, reason=reason)
        messages.success(request, f"Ended the connection to {row.client_name}.")
    return redirect("assistants:all-connections" if admin else "assistants:connections")


@login_required
@require_POST
def disconnect(request, pk):
    return _end(request, pk, admin=False, reason="Ended by the account holder.")


@login_required
@require_http_methods(["GET", "POST"])
def end_connection(request, pk):
    rows = _allowed(reading_account(request), admin=True)
    row = get_object_or_404(rows.select_related("user"), pk=pk)
    if row.ended_at or base.live_until(row, base.current_policy()) <= timezone.now():
        messages.info(request, "This connection has already ended.")
        return redirect("assistants:all-connections")
    form = EndConnectionForm(request.POST if request.method == "POST" else None)
    if form.is_bound and form.is_valid():
        return _end(request, pk, admin=True, reason=form.cleaned_data["reason"])
    return render(
        request,
        "assistants/connection_end.html",
        {
            "page_title": "End connection",
            "connection": row,
            "ticket_actions": _ticket_actions(row),
            "form": form,
            "cancel_url": reverse("assistants:all-connections"),
        },
    )
