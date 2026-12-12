"""A staff account's own display setting, reached from the account menu."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core import preferences
from core.audit import record_event
from core.forms import StyledForm
from core.models import UserPreference
from locations.timezones import additional_laboratories, automatic_zone, zone_choices

from .acting import hold_actor
from .models import User
from .roles import require_staff


class TimeZoneForm(StyledForm, forms.Form):
    timezone = forms.ChoiceField(label="Display time zone")

    def __init__(self, *args, automatic, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["timezone"].choices = [("auto", f"Automatic ({automatic})"), *zone_choices()]
        self.fields["timezone"].help_text = (
            "Automatic follows your active teams’ laboratory time zone. If you have no active "
            "teams or their time zones differ, it uses the organization’s time zone."
        )


@transaction.atomic
def _save(request, zone):
    actor = hold_actor(request.user)
    if actor is None:
        raise PermissionDenied
    require_staff(actor)
    # Serialize the before/after pair even when two tabs add the first preference at once.
    User.objects.select_for_update(no_key=True).get(pk=actor.pk)
    key = preferences.TIME_ZONE_KEY
    previous = (
        UserPreference.objects.filter(user=actor, key=key).values_list("value", flat=True).first()
    )
    previous = preferences.clean(key, previous)
    preferences.save(request, key, zone)
    if previous != zone:
        record_event(
            actor=actor,
            obj=actor,
            action="account.display_timezone_changed",
            before={"timezone": previous},
            after={"timezone": zone},
        )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def time_zone(request):
    require_staff(request.user)
    if not additional_laboratories().exists():
        raise Http404
    form = TimeZoneForm(
        request.POST if request.method == "POST" else None,
        automatic=automatic_zone(request.user),
        initial={
            "timezone": preferences.for_request(request).get(preferences.TIME_ZONE_KEY, "auto")
        },
    )
    if request.method == "POST" and form.is_valid():
        zone = form.cleaned_data["timezone"]
        try:
            _save(request, None if zone == "auto" else zone)
        except ValueError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, "Time zone saved.")
            return redirect("account-time-zone")
    return render(request, "accounts/time_zone.html", {"form": form, "page_title": "Time zone"})
