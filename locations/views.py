from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Prefetch, Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_safe

from accounts.roles import require_role, require_staff
from attachments import scanning
from core import modules
from core.concurrency import one_reading, reading_account
from core.grids import GridRequest, active_filters, shown
from core.lab_profile import CERTIFICATE_STATES, certificate_state
from core.lab_profile_forms import CertificateFilter
from core.lab_profile_views import certificate_list_query, menu_reading
from core.lists import list_rows, toolbar_context
from core.models import AuditEvent
from teams.models import Team

from .forms import LaboratoryForm, RegionForm
from .models import INITIAL_LABORATORY_ID, PerformingLaboratory, Region
from .services import save_laboratory, save_region

TITLE = "Regions and laboratories"


@login_required
@require_safe
def original_profile(request):
    """Keep existing bookmarks useful without assuming a target for old writes."""
    require_staff(request.user)
    return redirect(reverse("lab-profile", args=[INITIAL_LABORATORY_ID], query=request.GET))


def _setup_history():
    entries = list(
        AuditEvent.objects.filter(
            Q(action__in=("module.enabled", "module.disabled"))
            | Q(
                action__in=(
                    "region.created",
                    "region.updated",
                    "performing_laboratory.created",
                    "performing_laboratory.updated",
                )
            )
        )
        .select_related("actor")
        .order_by("-occurred_at", "-pk")[:20]
    )
    for entry in entries:
        values = entry.after or {}
        entry.detail = values.get("name") or modules.MODULES.get(values.get("key"), ("",))[0]
    return entries


@transaction.non_atomic_requests
@login_required
@require_safe
def overview(request):
    with one_reading():
        user = reading_account(request)
        require_staff(user)
        can_manage = modules.can_manage(user)
        laboratories = PerformingLaboratory.objects.order_by("-is_active", "name")
        context = {"page_title": TITLE, "can_manage": can_manage, **menu_reading(request, user)}
        if can_manage:
            laboratories = laboratories.prefetch_related(
                "regions",
                Prefetch(
                    "teams", queryset=Team.objects.filter(is_active=True), to_attr="active_teams"
                ),
            )
            context.update(
                regions=list(
                    Region.objects.prefetch_related("countries").order_by("-is_active", "name")
                ),
                modules=modules.states(),
                can_manage_modules=True,
                history=_setup_history(),
            )
        context["laboratories"] = list(laboratories)
    return render(request, "locations/overview.html", context)


@transaction.non_atomic_requests
@login_required
@require_safe
def certificates(request):
    """The setup dashboard's end-date counts span all performing laboratories."""
    with one_reading():
        user = reading_account(request)
        require_role(user, "admin")
        today = timezone.localdate(timezone=timezone.get_default_timezone())
        form = CertificateFilter(request.GET)
        chips = active_filters(request, form) if form.is_valid() else []
        columns = {
            "until": "valid_until",
            "laboratory": "laboratory__name",
            "authority": "authority",
        }
        try:
            grid = GridRequest.parse(request.GET, columns, "until")
        except ValueError as exc:
            return HttpResponseBadRequest(str(exc))
        rows = (
            list_rows(request.GET, **certificate_list_query(user, today))
            .select_related("laboratory", "evidence")
            .defer("evidence__data")
        )
        if form.is_valid():
            shown(request, grid)
        field = columns[grid.sort.removeprefix("-")]
        ordering = ("-" if grid.sort.startswith("-") else "") + field
        rows = rows.order_by(ordering, "laboratory__name", "authority", "pk")
        page = Paginator(rows, grid.per_page).get_page(grid.page_number)
        scanning.preload(row.evidence for row in page if row.evidence_id)
        for row in page:
            row.state = certificate_state(row, today)
            row.state_label, row.state_tone = CERTIFICATE_STATES[row.state]
        context = {
            "page_title": "Laboratory certificates",
            "page_obj": page,
            "sort": grid.sort,
            "per_page": grid.per_page,
            "filter_form": form,
            "active_filters": chips,
            **toolbar_context(form, chips, inline=CertificateFilter.base_fields),
            **menu_reading(request, user),
        }
    return render(request, "locations/certificates.html", context)


def _form(request, pk, kind, form_class, save, inactive_notice):
    require_role(request.user, "admin")
    current = get_object_or_404(form_class._meta.model, pk=pk) if pk is not None else None
    title = f"Edit {current.name}" if current else f"Add {kind}"
    form = form_class(request.POST if request.method == "POST" else None, instance=current)
    if request.method == "POST" and form.is_valid():
        try:
            obj = save(actor=request.user, **{f"{kind}_id": pk}, **form.cleaned_data)
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for name, errors in exc.message_dict.items():
                    form.add_error(name if name in form.fields else None, errors)
            else:
                form.add_error(None, exc)
        else:
            messages.success(request, f"{obj.name} saved.")
            if kind == "laboratory":
                return redirect("lab-profile", laboratory_id=obj.pk)
            return redirect("locations:overview")
    url = reverse("locations:overview")
    crumbs = [(TITLE, url)]
    if kind == "laboratory" and current:
        url = reverse("lab-profile", args=[pk])
        crumbs.append((current.name, url))
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Save changes" if current else f"Add {kind}",
            "form": form,
            "object": current,
            "inactive_notice": inactive_notice,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": url,
        },
    )


@login_required
def region_form(request, pk=None):
    return _form(request, pk, "region", RegionForm, save_region, "This region is inactive.")


@login_required
def laboratory_form(request, pk=None):
    return _form(
        request,
        pk,
        "laboratory",
        LaboratoryForm,
        save_laboratory,
        "Activate this laboratory before assigning active teams to it.",
    )
