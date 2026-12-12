"""The laboratory administrator’s team access setting and its recorded changes."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from accounts.roles import ALL_TEAMS_CAPABILITY, CAPABILITIES, require_role
from core.concurrency import one_reading, reading_account
from core.models import AuditEvent

from . import access
from .forms import TeamPolicyForm


@transaction.non_atomic_requests
@login_required
@require_GET
def overview(request):
    with one_reading():
        account = reading_account(request)
        require_role(account, "admin")
        policy = access.policy()
        history = list(
            AuditEvent.objects.filter(action=access.POLICY_CHANGED)
            .select_related("actor")
            .order_by("-occurred_at", "-pk")[:20]
        )
    for event in history:
        before = "On" if event.before["is_enabled"] else "Off"
        after = "On" if event.after["is_enabled"] else "Off"
        event.changes = (("Limit staff access by team", before, after),)
    return render(
        request,
        "teams/access_overview.html",
        {
            "page_title": "Team access",
            "policy": policy,
            "history": history,
            "grant_label": CAPABILITIES[ALL_TEAMS_CAPABILITY],
            "can_manage_grants": account.is_staff and account.is_superuser,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def policy_edit(request):
    require_role(reading_account(request), "admin")
    policy = access.policy()
    form = TeamPolicyForm(
        request.POST if request.method == "POST" else None,
        initial={
            "is_enabled": "on" if policy.is_enabled else "off",
            "expected_revision": policy.revision,
        },
    )
    if form.is_valid():
        try:
            access.set_policy(
                actor=request.user,
                is_enabled=form.cleaned_data["is_enabled"],
                expected_revision=form.cleaned_data["expected_revision"],
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Team access setting saved.")
            return redirect("teams:access-overview")
    return render(
        request,
        "teams/access_form.html",
        {
            "page_title": "Edit team access",
            "cancel_url": reverse("teams:access-overview"),
            "form": form,
        },
    )
