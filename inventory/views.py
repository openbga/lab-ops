"""The stock register, lot history and stock entry dialogs."""

from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Case, Count, Exists, OuterRef, Q, When
from django.forms.models import model_to_dict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_safe

from core.grids import chosen_query
from core.lists import list_response
from nonconformance.views import _drawn_in_reading, _errors

from . import forms, services
from .models import Item, Lot

form_methods = require_http_methods(["GET", "HEAD", "POST"])

FILTERS = {
    "low": Q(low=True),
    "empty": Q(available=0),
    "expiring": Q(expiring=True),
    "expired": Q(has_expired=True),
}


def _search(rows, data):
    if query := data["q"]:
        matches = Lot.objects.filter(item=OuterRef("pk")).filter(
            Q(number__icontains=query) | Q(location__icontains=query)
        )
        rows = rows.filter(Q(code__icontains=query) | Q(name__icontains=query) | Exists(matches))
    if data["laboratory"]:
        rows = rows.filter(laboratory=data["laboratory"])
    return rows


def _refine(rows, data):
    return _search(rows, data).filter(FILTERS.get(data["show"], Q()))


def _tabs(request, rows):
    filters = forms.ItemFilter(request.GET)
    if not filters.is_valid():
        return []
    totals = _search(rows, filters.cleaned_data).aggregate(
        total=Count("pk"),
        **{f"n_{key}": Count("pk", filter=test) for key, test in FILTERS.items()},
    )
    params = chosen_query(request)
    params.pop("page", None)
    tabs = []
    for key, label in forms.VIEWS:
        params["show"] = key
        count = totals[f"n_{key}"] if key else totals["total"]
        tabs.append(
            {
                "url": "?" + params.urlencode(),
                "label": f"{label} ({count})",
                "current": key == filters.cleaned_data["show"],
            }
        )
    return tabs


@login_required
@require_safe
@_drawn_in_reading
def register(request):
    rows = services.annotated_items(request.user).alias(
        stock_status=Case(When(available=0, then=2), When(low=True, then=1), default=0)
    )
    return list_response(
        request,
        queryset=rows,
        columns={
            "code": "code",
            "name": "name",
            "laboratory": "laboratory__name",
            "available": "available",
            "minimum": "minimum",
            "expiry": "next_expiry",
            "status": "stock_status",
        },
        default_sort="code",
        form_class=forms.ItemFilter,
        search_fields=(),
        filter_fields={},
        refine=_refine,
        inline=("laboratory", "show"),
        template="inventory/list.html",
        title=_("Inventory"),
        placeholder=_("Item code, name, lot or location"),
        extra={"can_manage": services.can_manage(request.user), "tabs": _tabs(request, rows)},
    )


def _crumbs(item=None, lot=None):
    crumbs = [(_("Inventory"), reverse("inventory:list"))]
    if item:
        crumbs.append((item.code, reverse("inventory:item", args=[item.pk])))
    if lot:
        crumbs.append((lot.number, reverse("inventory:lot", args=[lot.pk])))
    return crumbs


def _context(request, day, item, lot=None):
    return {
        "page_title": lot.number if lot else item.code,
        "crumbs": _crumbs(item, lot),
        "item": item,
        "lot": lot,
        "can_manage": item.laboratory.is_active and services.can_manage(request.user),
        "today": day,
        "soon": day + timedelta(days=services.EXPIRY_DAYS),
    }


@login_required
@require_safe
@_drawn_in_reading
def item_detail(request, pk):
    day = services.today()
    item = get_object_or_404(
        services.annotated_items(request.user, day=day).select_related("created_by"), pk=pk
    )
    lots = services.visible_lots(request.user, day=day).filter(item=item)
    edits = services.visible_item_edits(request.user).filter(item=item)
    return render(
        request,
        "inventory/item.html",
        {
            **_context(request, day, item),
            "history": Paginator(edits, 25).get_page(request.GET.get("history")),
            "lots": Paginator(lots, 25).get_page(request.GET.get("page")),
        },
    )


def _lot(request, pk):
    return get_object_or_404(services.visible_lots(request.user), pk=pk)


@login_required
@require_safe
@_drawn_in_reading
def lot_detail(request, pk):
    lot = _lot(request, pk)
    movements = services.visible_movements(request.user).filter(lot=lot).order_by("-revision")
    return render(
        request,
        "inventory/lot.html",
        {
            **_context(request, services.today(), lot.item, lot),
            "history": Paginator(movements, 25).get_page(request.GET.get("page")),
        },
    )


def _form(request, title, form_class, save, *, item=None, lot=None, edit_fields=()):
    if not services.can_manage(request.user) or (item and not item.laboratory.is_active):
        raise PermissionDenied
    target = {}
    initial = model_to_dict(lot or item, fields=edit_fields) if edit_fields else {}
    if lot:
        target["lot_id"] = lot.pk
    elif item:
        target["item_id"] = item.pk
    if lot or edit_fields:
        initial["revision"] = (lot or item).revision
    form = form_class(request.POST if request.method == "POST" else None, initial=initial)
    if item:
        for field in ("quantity", "minimum"):
            if field in form.fields:
                form.fields[field].widget.attrs["unit"] = item.unit
    if form.is_bound and form.is_valid():
        try:
            saved = save(actor=request.user, **target, **form.cleaned_data)
        except ValidationError as error:
            _errors(form, error)
        else:
            messages.success(request, _("Inventory updated."))
            return redirect(
                "inventory:item" if isinstance(saved, Item) else "inventory:lot", saved.pk
            )
    crumbs = _crumbs(item, lot)
    return render(
        request,
        "inventory/form.html",
        {
            "form": form,
            "page_title": title,
            "submit_label": _("Save changes") if edit_fields else title,
            "item": item,
            "lot": lot,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": crumbs[-1][1],
            "keep": f"inventory-{request.resolver_match.url_name}",
            "keep_id": (lot or item).pk if item else None,
        },
    )


@login_required
@form_methods
@_drawn_in_reading
def create(request):
    return _form(request, _("New item"), forms.ItemForm, services.create_item)


@login_required
@form_methods
@_drawn_in_reading
def receive_lot(request, pk):
    item = get_object_or_404(services.visible_items(request.user), pk=pk)
    return _form(request, _("Receive lot"), forms.LotForm, services.receive_lot, item=item)


@login_required
@form_methods
@_drawn_in_reading
def movement(request, pk):
    lot = _lot(request, pk)
    action = {
        "receive": (_("Receive stock"), forms.MovementForm, services.receive_stock),
        "issue": (_("Issue stock"), forms.MovementForm, services.issue_stock),
        "recount": (_("Recount stock"), forms.RecountForm, services.recount_stock),
    }[request.resolver_match.url_name]
    return _form(request, *action, item=lot.item, lot=lot)


@login_required
@form_methods
@_drawn_in_reading
def edit_item(request, pk):
    item = get_object_or_404(services.visible_items(request.user), pk=pk)
    return _form(
        request,
        _("Edit item"),
        forms.EditItemForm,
        services.edit_item,
        item=item,
        edit_fields=("name", "minimum"),
    )


@login_required
@form_methods
@_drawn_in_reading
def edit_lot(request, pk):
    lot = _lot(request, pk)
    return _form(
        request,
        _("Edit lot"),
        forms.EditLotForm,
        services.edit_lot,
        item=lot.item,
        lot=lot,
        edit_fields=("location", "expires_on"),
    )
