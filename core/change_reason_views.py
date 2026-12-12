"""Administrators maintain the wording offered on quality records."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import require_role

from .change_reasons import reason_field, save_reason
from .concurrency import one_reading, reading_account
from .forms import ActiveFilter, GroupedForm, StyledForm
from .lab_profile_views import _service_errors
from .lists import list_response
from .models import ChangeReason


class ReasonForm(StyledForm, GroupedForm, forms.Form):
    text = forms.CharField(
        label="Wording",
        max_length=200,
        help_text="One line for staff to reuse. Leave out patient and ticket details.",
    )
    active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to stop offering this wording. Earlier records keep their reasons.",
    )
    reason = reason_field()
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    groups = (
        ("Saved reason", (("text", "col-12"), ("active", "col-12"))),
        ("Change details", (("reason", "col-12"),)),
    )

    def __init__(self, data, *, entry):
        initial = {}
        if entry is not None:
            initial = {
                "text": entry.text,
                "active": entry.active,
                "expected_revision": entry.revision,
            }
        super().__init__(data, initial=initial)
        if entry is None:
            for key in ("active", "reason", "expected_revision"):
                del self.fields[key]


@transaction.non_atomic_requests
@login_required
@never_cache
@require_safe
def reason_list(request):
    with one_reading():
        require_role(reading_account(request), "admin")
        return list_response(
            request,
            queryset=ChangeReason.objects.alias(is_active=F("active")),
            columns={"text": "text", "status": "active"},
            default_sort="text",
            form_class=ActiveFilter,
            search_fields=("text",),
            filter_fields={},
            inline=("active",),
            placeholder="Find wording",
            template="core/change_reason_list.html",
            title="Saved reasons",
        )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def reason_form(request, pk=None):
    with one_reading():
        require_role(reading_account(request), "admin")
        entry = get_object_or_404(ChangeReason, pk=pk) if pk is not None else None
    form = ReasonForm(request.POST if request.method == "POST" else None, entry=entry)
    if form.is_valid():
        try:
            save_reason(actor=request.user, entry_id=pk, **form.cleaned_data)
        except ValidationError as exc:
            _service_errors(form, exc)
        else:
            messages.success(request, "Saved reason updated." if entry else "Saved reason added.")
            return redirect("change-reason-list")

    title = "Edit saved reason" if entry else "New saved reason"
    cancel = reverse("change-reason-list")
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "crumbs": [
                ("Security settings", reverse("security-settings")),
                ("Saved reasons", cancel),
                (title, None),
            ],
            "form": form,
            "submit_label": "Save changes" if entry else "Add reason",
            "cancel_url": cancel,
        },
    )
