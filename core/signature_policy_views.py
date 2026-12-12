"""Editing and reading the laboratory's signing policy on Security settings."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from . import signing_policy
from .concurrency import one_reading, reading_account
from .lab_profile_views import _service_errors
from .security_settings import duration_text
from .signature_policy_forms import POLICY_LABELS, SigningPolicyForm


def policy_rows(values):
    selected = values["independent_kinds"]
    shown = {
        "require_totp": "Yes" if values["require_totp"] else "No",
        "failure_limit": str(values["failure_limit"]),
        "refusal_minutes": duration_text(values["refusal_minutes"] * 60),
        "independent_kinds": ", ".join(
            label for kind, label in signing_policy.KIND_LABELS.items() if kind in selected
        )
        or "None selected",
    }
    return {POLICY_LABELS[name]: value for name, value in shown.items()}


def policy_change_label(event):
    """Describe the settings changed in this event, using its recorded before and after values."""
    before = policy_rows(event.before)
    after = policy_rows(event.after)
    changes = [
        f"{label} changed from {before[label]} to {value}."
        for label, value in after.items()
        if before[label] != value
    ]
    return " ".join(changes)


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def signing_policy_edit(request):
    with one_reading():
        if not signing_policy.can_manage(reading_account(request)):
            raise PermissionDenied("Your role does not permit this action.")
        policy = signing_policy.policy()
    form = SigningPolicyForm(
        request.POST if request.method == "POST" else None,
        initial={**signing_policy.values(policy), "expected_revision": policy.revision},
    )
    if request.method == "POST" and form.is_valid():
        try:
            _, changed = signing_policy.save_policy(
                actor=request.user,
                new={name: form.cleaned_data[name] for name in POLICY_LABELS},
                expected_revision=form.cleaned_data["expected_revision"],
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            _service_errors(form, exc)
        else:
            if changed:
                messages.success(request, "Signing policy saved.")
            else:
                messages.info(request, "No changes to save.")
            return redirect("security-settings")
    return render(
        request,
        "core/_signing_policy_form.html",
        {
            "page_title": "Edit signing policy",
            "form": form,
            "cancel_url": reverse("security-settings"),
        },
    )
