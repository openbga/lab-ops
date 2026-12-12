"""Staff register and the dialogs for managing equipment and recording events."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q, Value
from django.db.models.functions import Coalesce, Concat, Lower, NullIf, Trim
from django.forms.models import model_to_dict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from core.lists import list_response
from due.common import register_number
from locations.quality import WHOLE, filter_laboratory
from nonconformance.views import _drawn_in_reading, _errors

from . import forms, nc_links, selectors, services
from .history import ADAPTERS

TITLE = "Equipment"
form_methods = require_http_methods(["GET", "HEAD", "POST"])


def _today():
    return timezone.localdate(timezone=timezone.get_default_timezone())


@login_required
@require_safe
@_drawn_in_reading
def register(request):
    actor = selectors.staff(request.user)
    today = _today()

    def refine(rows, filters):
        rows = filter_laboratory(rows, filters["laboratory"])
        show = filters["show"]
        if show != "any":
            rows = rows.filter(retired_at__isnull=show != "retired")
        if show == "overdue":
            rows = rows.filter(Q(calibration_due_on__lt=today) | Q(maintenance_due_on__lt=today))
        return rows

    name = Trim(Concat("custodian__first_name", Value(" "), "custodian__last_name"))
    rows = (
        selectors.assets(actor)
        .select_related("laboratory", "custodian")
        .alias(
            search_number=register_number("EQ-", "pk"),
            custodian_name=Coalesce(NullIf(name, Value("")), "custodian__username"),
            lab_name=Coalesce("laboratory__name", Value(WHOLE)),
            tag_order=Lower("tag"),
            retired=Q(retired_at__isnull=False),
        )
    )
    return list_response(
        request,
        queryset=rows,
        columns={
            "number": "pk",
            "status": "retired",
            "tag": "tag_order",
            "name": "name",
            "laboratory": "lab_name",
            "location": "location",
            "custodian": "custodian_name",
            "calibration": "calibration_due_on",
            "maintenance": "maintenance_due_on",
        },
        default_sort="tag",
        form_class=forms.AssetFilter,
        search_fields=("search_number", "tag", "name", "serial_number", "location"),
        filter_fields={},
        inline=("show", "laboratory"),
        refine=refine,
        template="equipment/list.html",
        title=TITLE,
        placeholder="Number, tag, name, serial number or location",
        extra={"can_manage": selectors.can_manage(actor), "today": today},
    )


def _asset(actor, pk):
    return get_object_or_404(
        selectors.assets(actor).select_related("laboratory", "custodian", "retired_by"), pk=pk
    )


def _crumbs(asset):
    crumbs = [(TITLE, reverse("equipment:list"))]
    if asset:
        crumbs.append((asset.number, reverse("equipment:detail", args=[asset.pk])))
    return crumbs


@login_required
@require_safe
@_drawn_in_reading
def detail(request, pk):
    actor = selectors.staff(request.user)
    asset = _asset(actor, pk)
    links = nc_links.for_asset(actor, asset)
    toc = [("equipment-details-heading", "Equipment details"), ("events-heading", "Events")]
    if links is not None:
        toc.append(("nonconformances-heading", "Nonconformances"))
    toc.append(("history-heading", "History"))
    return render(
        request,
        "equipment/detail.html",
        {
            "page_title": asset.number,
            "crumbs": _crumbs(asset),
            "toc": toc,
            "asset": asset,
            "today": _today(),
            "can_manage": not asset.retired_at and selectors.can_manage(actor),
            "can_record": not asset.retired_at and selectors.can_record(actor, asset),
            "events": asset.events.select_related("recorded_by"),
            "nc_links": links,
            "history": ADAPTERS["equipment"].events(asset).select_related("actor"),
        },
    )


def _form(
    request,
    form_class,
    save,
    *,
    title,
    success,
    asset=None,
    event=None,
    initial=None,
    submit=None,
    destructive=False,
):
    values = initial or {}
    target = {}
    if asset:
        if asset.retired_at and request.method != "POST":
            messages.info(request, "This equipment is retired and its record is read-only.")
            return redirect("equipment:detail", asset.pk)
        target["asset"] = asset
        values["expected_revision"] = asset.revision
    if event:
        target["event"] = event
    form = form_class(request.POST if request.method == "POST" else None, initial=values)
    if form.is_bound and form.is_valid():
        try:
            saved = save(actor=request.user, **target, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, success)
            return redirect("equipment:detail", (asset or saved).pk)

    crumbs = _crumbs(asset)
    return render(
        request,
        "equipment/form.html",
        {
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            "form": form,
            "asset": asset,
            "event": event,
            "keep": f"equipment-{request.resolver_match.url_name}",
            "keep_id": (event or asset).pk if asset else None,
            "cancel_url": crumbs[-1][1],
            "submit_label": submit or title,
            "destructive": destructive,
        },
    )


def _manager(request):
    actor = selectors.staff(request.user)
    if not selectors.can_manage(actor):
        raise PermissionDenied
    return actor


@login_required
@form_methods
@_drawn_in_reading
def create(request):
    _manager(request)
    return _form(
        request,
        forms.AssetForm,
        services.create,
        title="Register equipment",
        success="Equipment registered.",
    )


@login_required
@form_methods
@_drawn_in_reading
def edit(request, pk):
    asset = _asset(_manager(request), pk)
    return _form(
        request,
        forms.EditForm,
        services.edit,
        asset=asset,
        initial=model_to_dict(asset, fields=forms.AssetForm.base_fields),
        title="Edit equipment",
        submit="Save changes",
        success="Equipment updated.",
    )


@login_required
@form_methods
@_drawn_in_reading
def retire(request, pk):
    return _form(
        request,
        forms.RetireForm,
        services.retire,
        asset=_asset(_manager(request), pk),
        title="Retire equipment",
        destructive=True,
        success="Equipment retired.",
    )


def _for_event(request, pk):
    actor = selectors.staff(request.user)
    asset = _asset(actor, pk)
    if not selectors.can_record(actor, asset):
        raise PermissionDenied
    return asset


@login_required
@form_methods
@_drawn_in_reading
def record(request, pk):
    return _form(
        request,
        forms.EventForm,
        services.record,
        asset=_for_event(request, pk),
        title="Record event",
        success="Event recorded.",
    )


@login_required
@form_methods
@_drawn_in_reading
def correct(request, pk, event_pk):
    asset = _for_event(request, pk)
    event = get_object_or_404(asset.events, pk=event_pk)
    return _form(
        request,
        forms.CorrectForm,
        services.correct,
        asset=asset,
        event=event,
        initial=model_to_dict(event, fields=forms.CorrectForm.base_fields),
        title="Correct event",
        submit="Save changes",
        success="Event corrected.",
    )
