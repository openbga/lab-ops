from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from accounts.roles import require_role
from core.models import AuditEvent
from teams.models import Team

from .forms import LaboratoryForm, RegionForm
from .models import PerformingLaboratory, Region
from .services import save_laboratory, save_region

TITLE = "Regions and laboratories"


@login_required
@require_safe
def overview(request):
    require_role(request.user, "admin")
    return render(
        request,
        "locations/overview.html",
        {
            "page_title": TITLE,
            "regions": Region.objects.prefetch_related("countries").order_by("-is_active", "name"),
            "laboratories": PerformingLaboratory.objects.prefetch_related(
                "regions",
                Prefetch(
                    "teams", queryset=Team.objects.filter(is_active=True), to_attr="active_teams"
                ),
            ).order_by("-is_active", "name"),
            "history": AuditEvent.objects.filter(
                object_type__in=[Region._meta.label_lower, PerformingLaboratory._meta.label_lower]
            )
            .select_related("actor")
            .order_by("-occurred_at", "-pk")[:20],
        },
    )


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
            return redirect("locations:overview")
    url = reverse("locations:overview")
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Save changes" if current else f"Add {kind}",
            "form": form,
            "object": current,
            "inactive_notice": inactive_notice,
            "crumbs": [(TITLE, url), (title, None)],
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
