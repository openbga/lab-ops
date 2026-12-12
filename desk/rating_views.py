"""Configure service ratings from Desk reports."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.concurrency import one_reading, reading_account
from core.forms import REASON_HELP, StyledForm

from . import rating_settings


class RatingSettingsForm(StyledForm, forms.Form):
    enabled = forms.BooleanField(
        required=False,
        label="Ask for service ratings",
        help_text=(
            "Ask the original requester in the portal when a ticket is resolved. "
            "Restricted and privacy tickets are excluded. Turning this off hides the question "
            "and keeps past counts."
        ),
    )
    reason = forms.CharField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=REASON_HELP,
    )
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)


@transaction.non_atomic_requests
@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def settings(request):
    form = RatingSettingsForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            rating_settings.update(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Service rating settings saved.")
            return redirect("desk:reports")

    with one_reading():
        current = rating_settings.current(reading_account(request))
        if form.is_bound:
            form.data = form.data.copy()
            form.data["expected_revision"] = str(current.revision)
            if form.errors.pop("expected_revision", None):
                form.add_error(None, "Review the current setting and try again.")
        else:
            form.initial.update(enabled=current.enabled, expected_revision=current.revision)
        return render(
            request,
            "desk/reports/rating_settings.html",
            {
                "page_title": "Service rating settings",
                "form": form,
                "current": current,
                "cancel_url": reverse("desk:reports"),
            },
        )
