"""Region access setup. The setting and the grant forms all return to the overview."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from accounts import grant_ends
from accounts.roles import require_role
from core.concurrency import one_reading, reading_account, record_token
from core.grids import GridRequest, shown
from core.lookups import role_holders
from core.models import AuditEvent

from . import services
from .forms import AddGrantForm, EditGrantForm, PolicyForm, RemoveGrantForm
from .models import RegionGrant


def _history():
    events = list(
        AuditEvent.objects.filter(
            action__in=(
                services.GRANTED,
                services.REVOKED,
                services.END_CHANGED,
                services.POLICY_CHANGED,
            )
        )
        .select_related("actor")
        .order_by("-occurred_at", "-pk")[:20]
    )
    for event in events:
        values = event.after or event.before
        if event.action == services.POLICY_CHANGED:
            event.detail = "Turned on" if values["is_enabled"] else "Turned off"
        else:
            event.detail = f"{values['username']} · {values['region_name']}"
            if event.action == services.END_CHANGED:
                event.detail += (
                    f" · {event.before['last_day'] or 'No end'} → {values['last_day'] or 'No end'}"
                )
            elif values["last_day"]:
                event.detail += f" · Last day {values['last_day']}"
    return events


@transaction.non_atomic_requests
@login_required
@require_GET
def overview(request):
    with one_reading():
        require_role(reading_account(request), "admin")
        grants = (
            RegionGrant.objects.current()
            .select_related("user", "region", "granted_by")
            .annotate(
                ended=grant_ends.has_ended(),
                staff=Exists(role_holders().filter(pk=OuterRef("user_id"))),
            )
        )
        columns = {"account": "user__username"}
        try:
            grid = shown(request, GridRequest.parse(request.GET, columns, "account"))
        except ValueError:
            grid = GridRequest.parse({}, columns, "account")
        page = grid.page(grants, columns)
        for grant in page:
            grant.last_day = grant_ends.last_day_of(grant.ends_at)
        context = {
            "page_title": "Region access",
            "policy": services.policy(),
            "missing": list(services.uncovered_staff()),
            "grants": page,
            "zone": grant_ends.zone(),
            "history": _history(),
        }
    return render(request, "region_access/overview.html", context)


def _data(request):
    require_role(reading_account(request), "admin")
    return request.POST if request.method == "POST" else None


def _save(request, form, service, message, **values):
    try:
        service(actor=request.user, reason=form.cleaned_data["reason"], **values)
    except ValidationError as exc:
        if hasattr(exc, "error_dict"):
            for name, errors in exc.error_dict.items():
                form.add_error(name if name in form.fields else None, errors)
        else:
            form.add_error(None, exc)
        return False
    messages.success(request, message)
    return True


def _form(request, form, title, submit="Save changes", **context):
    return render(
        request,
        "region_access/form.html",
        {
            "page_title": title,
            "cancel_url": reverse("region_access:overview"),
            "submit_label": submit,
            "form": form,
            **context,
        },
    )


@login_required
def policy_edit(request):
    data = _data(request)
    policy = services.policy()
    form = PolicyForm(
        data,
        initial={
            "is_enabled": "on" if policy.is_enabled else "off",
            "expected_revision": policy.revision,
        },
    )
    if form.is_valid() and _save(
        request,
        form,
        services.set_policy,
        "Region access setting saved.",
        is_enabled=form.cleaned_data["is_enabled"],
        expected_revision=form.cleaned_data["expected_revision"],
    ):
        return redirect("region_access:overview")
    return _form(
        request,
        form,
        "Edit region access",
        missing=services.uncovered_staff() if not policy.is_enabled else [],
    )


@login_required
def grant_add(request):
    form = AddGrantForm(_data(request), initial={"user": request.GET.get("user")})
    if form.is_valid() and _save(
        request,
        form,
        services.add_grant,
        "Region grant added.",
        user_id=form.cleaned_data["user"].pk,
        region_id=form.cleaned_data["region"],
        last_day=form.cleaned_data["last_day"],
    ):
        return redirect("region_access:overview")
    return _form(request, form, "Add region grant", "Add region grant")


@login_required
def grant_edit(request, pk, remove=False):
    data = _data(request)
    grant = get_object_or_404(RegionGrant.objects.select_related("user", "region").current(), pk=pk)
    last_day = grant_ends.last_day_of(grant.ends_at)
    form_class = RemoveGrantForm if remove else EditGrantForm
    form = form_class(
        data,
        initial={
            "last_day": last_day,
            "shown_day": last_day,
            "original_state": record_token(grant),
        },
    )
    if form.is_valid():
        end = (
            {}
            if remove
            else {
                "last_day": form.cleaned_data["last_day"],
                "shown_day": form.cleaned_data["shown_day"],
            }
        )
        if _save(
            request,
            form,
            services.revoke_grant if remove else services.change_end,
            "Region grant removed." if remove else "Last day changed.",
            grant_id=grant.pk,
            user_id=grant.user_id,
            original_state=form.cleaned_data["original_state"],
            **end,
        ):
            return redirect("region_access:overview")
    return _form(
        request,
        form,
        "Remove region grant" if remove else "Edit last day",
        "Remove region grant" if remove else "Save changes",
        grant=grant,
        remove=remove,
        last_day=last_day,
    )
