"""Optional links owned by the nonconformance, shown on both record pages."""

from django import forms
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import path

from core.change_reasons import reason_field
from core.modules import module_view
from nonconformance import selectors as nc_access
from nonconformance import services, views
from nonconformance.forms import ReasonForm, RevisionForm
from nonconformance.models import EquipmentLink

from . import selectors


def for_asset(actor, asset):
    """None hides the whole panel while either module is unavailable."""
    if not nc_access.module_on_for(actor) or not selectors.can_read(actor):
        return None
    return asset.nonconformance_links.filter(
        nonconformance__in=nc_access.staff_nonconformances(actor), removed_at=None
    ).select_related("nonconformance", "added_by")


class LinkEquipmentForm(RevisionForm):
    equipment = forms.CharField(
        label="Equipment tag or number",
        max_length=64,
        help_text="Enter the tag or the full number from Equipment, such as DISP-01 or EQ-000001.",
    )
    reason = reason_field(max_length=4000)


@module_view("equipment")
@module_view("nonconformance")
@login_required
@views._drawn_in_reading
def link(request, nc_pk):
    actor = selectors.staff(request.user)
    nc = views._record_or_404(actor, nc_pk)
    form = LinkEquipmentForm(request.POST or None, initial=views._revision(nc))
    return views._form_response(
        request,
        nc,
        form,
        title="Link equipment",
        submit_label="Link equipment",
        apply=lambda data: services.link_equipment(actor=actor, nc=nc, **data),
        allowed=services.can_work(actor, nc),
        refusal=services.WORK,
        success="Equipment linked.",
        keep=views._key(nc.pk, "equipment-link"),
        notes=(f"Link current or retired equipment to {nc.number}.",),
        unavailable=views._closed(nc),
    )


@module_view("equipment")
@module_view("nonconformance")
@login_required
@views._drawn_in_reading
def unlink(request, nc_pk, link_pk):
    actor = selectors.staff(request.user)
    key = views._key(nc_pk, "equipment", link_pk, "remove")
    taken = views._take(request, key)
    row = get_object_or_404(
        EquipmentLink.objects.select_related("nonconformance", "asset"),
        pk=link_pk,
        nonconformance_id=nc_pk,
        nonconformance__in=nc_access.staff_nonconformances(actor),
        asset__in=selectors.assets(actor),
    )
    nc = row.nonconformance
    if row.removed_at and not (
        views._posted_earlier(request, nc.revision) or views._typed_earlier(taken, nc.revision)
    ):
        raise Http404("No such equipment link.")
    form = ReasonForm(request.POST or None, initial=views._revision(nc))
    return views._form_response(
        request,
        nc,
        form,
        title="Remove equipment link",
        submit_label="Remove link",
        apply=lambda data: services.unlink_equipment(actor=actor, nc=nc, link=row, **data),
        allowed=services.can_work(actor, nc),
        refusal=services.WORK,
        success="Equipment link removed.",
        destructive=True,
        notes=(
            f"Remove the link between {nc.number} and {row.asset.number} · {row.asset}.",
            "The link stays in the history with your reason.",
        ),
        keep=key,
        taken=taken,
        unavailable=views._closed(nc),
    )


nc_urls = [
    path("nonconformances/<int:nc_pk>/link/", link, name="link"),
    path("nonconformances/<int:nc_pk>/links/<int:link_pk>/remove/", unlink, name="unlink"),
]
