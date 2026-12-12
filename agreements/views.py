"""Supplier register, record and forms for staff with deployment-wide scope."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Lower
from django.forms.models import model_to_dict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading, reading_account
from core.history import read_history
from core.lists import list_response
from due.common import register_number
from nonconformance.views import _drawn_in_reading, _errors

from . import forms, selectors, suppliers
from .supplier_history import FAMILY

TITLE = "Suppliers"
form_methods = require_http_methods(["GET", "HEAD", "POST"])


def _scope_lifecycle(rows, filters):
    show = filters["show"]
    if show != "any":
        rows = rows.filter(retired_at__isnull=show != "retired")
    return rows


@login_required
@require_safe
@_drawn_in_reading
def supplier_list(request):
    actor = selectors.require_manager(request.user)
    rows = selectors.suppliers(actor).alias(
        search_number=register_number("SUP-", "pk"),
        name_order=Lower("name"),
        retired=Q(retired_at__isnull=False),
    )
    return list_response(
        request,
        queryset=rows,
        columns={
            "number": "pk",
            "name": "name_order",
            "kind": "kind",
            "approval": "approval",
            "evaluation": "evaluated_on",
            "status": "retired",
        },
        default_sort="name",
        form_class=forms.SupplierFilter,
        search_fields=("search_number", "name", "service", "certificate_number"),
        filter_fields={"kind": "kind", "approval": "approval"},
        inline=("show", "kind", "approval"),
        refine=_scope_lifecycle,
        placeholder="Number, name, service or certificate number",
        template="agreements/supplier_list.html",
        title=TITLE,
    )


def _supplier(actor, pk):
    return get_object_or_404(selectors.suppliers(actor).select_related("retired_by"), pk=pk)


def _crumbs(record):
    crumbs = [(TITLE, reverse("agreements:list"))]
    if record is not None:
        crumbs.append((record.name, reverse("agreements:supplier", args=[record.pk])))
    return crumbs


@login_required
@require_safe
@_drawn_in_reading
def supplier(request, pk):
    actor = selectors.require_manager(request.user)
    record = _supplier(actor, pk)
    rows = selectors.agreements(actor).filter(supplier=record).order_by("-pk")
    return render(
        request,
        "agreements/supplier_detail.html",
        {
            "page_title": record.name,
            "crumbs": _crumbs(record),
            "toc": [
                ("supplier-details-heading", "Supplier details"),
                ("agreements-heading", "Agreements"),
                ("history-heading", "History"),
            ],
            "supplier": record,
            "agreements": Paginator(rows, 10).get_page(request.GET.get("agreements")),
            "history": read_history(actor, FAMILY, record.pk).entries,
        },
    )


def _form(request, form_class, save, *, title, success, pk=None, submit=None, destructive=False):
    data = request.POST if request.method == "POST" else None

    def draw():
        actor = selectors.require_manager(reading_account(request))
        record = _supplier(actor, pk) if pk is not None else None
        initial = {}
        if record is not None:
            initial = model_to_dict(record, fields=form_class.base_fields)
            initial["expected_revision"] = record.revision
        return actor, record, form_class(data, initial=initial)

    def render_form(record, form):
        crumbs = _crumbs(record)
        return render(
            request,
            "agreements/supplier_form.html",
            {
                "page_title": title,
                "crumbs": [*crumbs, (title, None)],
                "cancel_url": crumbs[-1][1],
                "submit_label": submit or title,
                "destructive": destructive,
                "blocked": record is not None and record.retired_at is not None,
                "form": form,
                "supplier": record,
                "keep": f"supplier-{request.resolver_match.url_name}",
                "keep_id": pk,
            },
        )

    with one_reading():
        actor, record, form = draw()
        if not form.is_bound or (record is not None and record.retired_at) or not form.is_valid():
            return render_form(record, form)

    target = {"supplier": record} if record is not None else {}
    try:
        saved = save(actor=actor, **target, **form.cleaned_data)
    except ValidationError as error:
        # Recheck access and state before drawing errors from an attempted change.
        with one_reading():
            _, record, form = draw()
            _errors(form, error)
            return render_form(record, form)
    messages.success(request, success)
    return redirect("agreements:supplier", pk=saved.pk)


@transaction.non_atomic_requests
@login_required
@form_methods
def create(request):
    return _form(
        request,
        forms.SupplierForm,
        suppliers.create,
        title="Register supplier",
        success="Supplier registered.",
    )


@transaction.non_atomic_requests
@login_required
@form_methods
def edit(request, pk):
    return _form(
        request,
        forms.EditForm,
        suppliers.edit,
        pk=pk,
        title="Edit supplier",
        submit="Save changes",
        success="Supplier updated.",
    )


@transaction.non_atomic_requests
@login_required
@form_methods
def retire(request, pk):
    return _form(
        request,
        forms.RetireForm,
        suppliers.retire,
        pk=pk,
        title="Retire supplier",
        destructive=True,
        success="Supplier retired.",
    )
