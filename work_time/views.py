"""Staff-only ticket actions and the laboratory's resolution setting."""

from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from core.models import AccessKind
from desk import views as desk

from . import policy, services
from .forms import CorrectTimeForm, RecordTimeForm, TimePolicyForm
from .models import TimeEntry


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def time_entry(request, pk, record_id=None):
    ticket = desk._request_or_404(request.user, pk)
    initial = desk._revision(request, ticket)
    worker = request.user
    zone = services.work_zone(ticket)
    if record_id is None:
        title = "Record time"
        form_class = RecordTimeForm
        initial["worked_on"] = timezone.localdate(timezone=ZoneInfo(zone))
    else:
        record = get_object_or_404(ticket.time_entries.select_related("person"), pk=record_id)
        if not services.can_correct(request.user, record):
            raise PermissionDenied
        if request.method != "POST" and hasattr(record, "correction"):
            raise Http404("This time entry has already been corrected.")
        worker = record.person
        title = "Correct time"
        form_class = CorrectTimeForm
        initial.update(
            minutes=record.minutes, worked_on=record.worked_on, work_note=record.work_note
        )
    # A dialog above the ticket must not duplicate the composer's field IDs.
    form = form_class(
        request.POST if request.method == "POST" else None,
        initial=initial,
        auto_id="id_time_%s",
    )

    form.fields["worked_on"].widget.zone = zone

    def apply(data):
        if record_id is None:
            services.record(actor=request.user, ticket=ticket, **data)
            return "Time recorded."
        try:
            services.correct(actor=request.user, ticket=ticket, record_id=record_id, **data)
        except TimeEntry.DoesNotExist:
            raise Http404("No such time entry.") from None
        return "Time corrected."

    return desk._action_form(
        request,
        ticket,
        form,
        title=title,
        submit_label=title,
        apply=apply,
        template="work_time/action.html",
        extra={"worker": worker},
        access_kind=AccessKind.TICKET if record_id is not None else None,
    )


@transaction.non_atomic_requests  # release the read lock before updating the policy
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def settings(request):
    current = policy.current(request.user)
    cancel_url = reverse("desk:request-list")
    form = TimePolicyForm(request.POST if request.method == "POST" else None, current=current)
    if request.method == "POST" and form.is_valid():
        try:
            policy.update(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            desk._errors(form, exc)
        else:
            messages.success(request, "Time worked settings saved.")
            return redirect(cancel_url)
    return render(
        request,
        "work_time/settings.html",
        {"page_title": "Time worked settings", "form": form, "cancel_url": cancel_url},
    )
