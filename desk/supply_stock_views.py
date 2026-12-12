"""Count client supplies from a lead's team, including before the first order."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter, StyledForm
from core.lists import list_response
from jobs.actor import is_system_account
from request_forms.models import CatalogItem
from request_forms.stock_models import STOCK_DIGITS, STOCK_PLACES

from .supply_stock import (
    STALE,
    available_items,
    lead_memberships,
    record_count,
    stock_history,
    stock_today,
    stock_token,
)


class StockCountForm(StyledForm, forms.Form):
    token = forms.CharField(widget=forms.HiddenInput, max_length=64)
    counted_on = forms.DateField(
        label="Counted on", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
    )
    quantity = forms.DecimalField(
        label="Count", max_digits=STOCK_DIGITS, decimal_places=STOCK_PLACES, min_value=0
    )
    minimum = forms.DecimalField(
        label="Minimum",
        max_digits=STOCK_DIGITS,
        decimal_places=STOCK_PLACES,
        min_value=0,
        required=False,
        help_text="Leave blank for no low-stock flag. A count at or below the minimum is low.",
    )
    correct = forms.BooleanField(
        label="Correct the last count",
        required=False,
        help_text="Keep the date of the last count unless you are correcting it.",
    )
    reason = forms.CharField(
        label="Correction reason",
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, data, *, team, item, latest):
        comparable = latest is not None and latest.unit == item.unit
        today = stock_today(team.laboratory)
        older_count = comparable and latest.counted_on != today
        super().__init__(
            data,
            initial={
                "token": stock_token(team, item, latest),
                "counted_on": None if older_count else today,
                "minimum": latest.minimum if comparable else None,
            },
        )
        if older_count:
            self.fields["counted_on"].help_text = (
                "Enter the day you counted. Keep the last count’s date to correct only its "
                "quantity or minimum."
            )
        for name in ("quantity", "minimum"):
            self.fields[name].widget.attrs.update({"unit": item.unit, "inputmode": "decimal"})
        if not comparable and not (data and (data.get("correct") or data.get("reason"))):
            self.fields.pop("correct")
            self.fields.pop("reason")
        self.current_token = self.initial["token"]

    def clean(self):
        data = super().clean()
        if any(len(self.data.getlist(name)) > 1 for name in self.fields):
            raise forms.ValidationError("Submit one value per field.")
        return data


def _lead_team(actor, team_id):
    require_staff(actor)
    if is_system_account(actor):
        raise PermissionDenied
    member = get_object_or_404(
        lead_memberships(actor).select_related("team__laboratory"), team_id=team_id
    )
    return member.team


@transaction.non_atomic_requests
@login_required
@require_safe
def stock_list(request, pk):
    with one_reading():
        actor = reading_account(request)
        team = _lead_team(actor, pk)
        latest = stock_history(laboratory_id=team.laboratory_id, item_id=OuterRef("pk"))
        items = (
            available_items(actor)
            .select_related("catalog")
            .annotate(
                stock_quantity=Subquery(latest.values("quantity")[:1]),
                stock_minimum=Subquery(latest.values("minimum")[:1]),
                stock_date=Subquery(latest.values("counted_on")[:1]),
                stock_unit=Subquery(latest.values("unit")[:1]),
            )
        )
        return list_response(
            request,
            queryset=items,
            columns={"item": "name", "catalog": "catalog__name"},
            default_sort="item",
            form_class=SearchFilter,
            search_fields=("name", "code", "catalog__name"),
            filter_fields={},
            template="desk/supply_stock_list.html",
            title="Supply stock",
            placeholder="Item, code or catalog",
            extra={"team": team, "clear_url": request.path},
        )


def _stock_item(request, pk, item_pk):
    actor = reading_account(request)
    team = _lead_team(actor, pk)
    item = get_object_or_404(available_items(actor).select_related("catalog"), pk=item_pk)
    history = stock_history(laboratory_id=team.laboratory_id, item_id=item.pk).select_related(
        "actor"
    )
    return team, item, history


def _render_item(request, team, item, history, latest, form):
    stale = form["token"].value() != stock_token(team, item, latest)
    if stale:
        form.add_error(None, STALE)
    trail = [
        ("Teams", reverse("teams:team-list")),
        (team.name, reverse("teams:team-detail", args=[team.pk])),
        ("Supply stock", reverse("teams:supply-stock", args=[team.pk])),
        (item.name, None),
    ]
    return render(
        request,
        "desk/supply_stock_item.html",
        {
            "page_title": item.name,
            "crumbs": trail,
            "team": team,
            "item": item,
            "form": form,
            "stale": stale,
            "stock_history": Paginator(history, 25).get_page(request.GET.get("history")),
            "current": latest if latest and latest.unit == item.unit else None,
        },
    )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def stock_item(request, pk, item_pk):
    data = request.POST if request.method == "POST" else None
    with one_reading():
        team, item, history = _stock_item(request, pk, item_pk)
        latest = history.first()
        form = StockCountForm(data, team=team, item=item, latest=latest)
        if form["token"].value() != form.current_token or not form.is_valid():
            return _render_item(request, team, item, history, latest, form)
    try:
        record_count(actor=request.user, team_id=pk, item_id=item_pk, **form.cleaned_data)
    except CatalogItem.DoesNotExist:
        raise Http404 from None
    except ValidationError as exc:
        if getattr(exc, "code", None) != "stale":
            form.add_error(None, exc)
        with one_reading():
            team, item, history = _stock_item(request, pk, item_pk)
            return _render_item(request, team, item, history, history.first(), form)
    messages.success(request, "Stock count recorded.")
    return redirect("teams:supply-stock-item", pk=pk, item_pk=item_pk)
