"""Site schedules and the reader's ordinary pickup tickets."""

from calendar import day_name
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from clients.permissions import require_client_manager
from core.concurrency import one_reading, reading_account
from desk.selectors import staff_requests

from . import services
from .forms import ScheduleForm, StopForm
from .models import Occurrence, Outcome, Schedule
from .outcomes import pickup_summary


def _site(request, client_id, site_id):
    actor = reading_account(request)
    return get_object_or_404(
        services.sites_for(actor).select_related("client"), pk=site_id, client_id=client_id
    )


def _crumbs(location):
    return [
        ("Client organizations", reverse("clients:client-list")),
        (
            location.client.name,
            reverse("clients:client-detail", args=[location.client_id]) + "#sites-heading",
        ),
        ("Standing pickups", reverse("pickups:site", args=[location.client_id, location.pk])),
    ]


def _tickets(request, location):
    tickets = staff_requests(request.user).filter(client=location.client, site=location)
    visits = (
        Occurrence.objects.filter(schedule__site=location, ticket__in=tickets)
        .select_related("schedule", "ticket", "escalation")
        .prefetch_related(
            Prefetch(
                "outcomes",
                queryset=Outcome.objects.only("occurrence", "revision", "status", "created_at")
                .order_by("occurrence_id", "-revision")
                .distinct("occurrence_id"),
            )
        )
        .order_by("-service_date", "-starts_at", "-pk")
    )
    page = Paginator(visits, 20).get_page(request.GET.get("page"))
    for visit in page:
        visit.summary = pickup_summary(visit)
    return page


@transaction.non_atomic_requests
@login_required
@never_cache
@require_safe
def site(request, client_id, site_id):
    with one_reading():
        location = _site(request, client_id, site_id)
        schedules = list(
            location.pickup_schedules.select_related("category__parent", "actor", "stop__actor")
            .annotate(
                category_available=Exists(
                    services.eligible_categories().filter(pk=OuterRef("category_id"))
                )
            )
            .order_by("-created_at", "-pk")
        )
        history = []
        now = timezone.now()
        for schedule in schedules:
            schedule.days = ", ".join(day_name[i] for i in schedule.weekdays)
            schedule.ended = (
                schedule.last_on
                and schedule.last_on < now.astimezone(ZoneInfo(schedule.time_zone)).date()
            )
            history.append((f"Created schedule {schedule.pk}", schedule))
            if hasattr(schedule, "stop"):
                history.append((f"Stopped schedule {schedule.pk}", schedule.stop))
        history.sort(key=lambda event: event[1].created_at)
        return render(
            request,
            "pickups/site.html",
            {
                "page_title": "Standing pickups",
                "crumbs": _crumbs(location),
                "site": location,
                "active": location.is_active and location.client.is_active,
                "schedules": schedules,
                "tickets": _tickets(request, location),
                "history": history,
            },
        )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def create(request, client_id, site_id):
    return _change(request, client_id, site_id, None)


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def stop(request, client_id, site_id, schedule_id):
    return _change(request, client_id, site_id, schedule_id)


def _change(request, client_id, site_id, schedule_id):
    stopping = schedule_id is not None
    title = "Stop standing pickup" if stopping else "New standing pickup"
    data = request.POST if request.method == "POST" else None
    with one_reading():
        location = _site(request, client_id, site_id)
        require_client_manager(request.user)
        schedule = None
        if stopping:
            schedule = get_object_or_404(Schedule, site=location, pk=schedule_id, stop__isnull=True)
        elif not location.is_active or not location.client.is_active:
            raise Http404
        form = StopForm(data) if stopping else ScheduleForm(data)
        crumbs = _crumbs(location)
        cancel_url = crumbs[-1][1]
        context = {
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            "site": location,
            "schedule": schedule,
            "form": form,
            "submit_label": title if stopping else "Create standing pickup",
            "cancel_url": cancel_url,
        }
        if not form.is_valid():
            return render(request, "pickups/form.html", context)

    # The service takes its own locks and checks the current scope and state again.
    target = dict(actor=request.user, client_id=client_id, site_id=site_id)
    try:
        if stopping:
            services.stop_schedule(**target, schedule_id=schedule_id, **form.cleaned_data)
        else:
            values = form.cleaned_data.copy()
            services.create_schedule(**target, category_id=values.pop("category"), **values)
    except ValidationError as exc:
        with one_reading():
            location = _site(request, client_id, site_id)
            context["site"] = location
            context["crumbs"] = [*_crumbs(location), (title, None)]
            require_client_manager(request.user)
            if not stopping:
                form = context["form"] = ScheduleForm(data)
                form.is_valid()
            if hasattr(exc, "message_dict"):
                for name, errors in exc.message_dict.items():
                    form.add_error(name if name in form.fields else None, errors)
            else:
                form.add_error(None, exc)
            return render(request, "pickups/form.html", context)
    messages.success(
        request, "Standing pickup stopped." if stopping else "Standing pickup created."
    )
    return redirect(cancel_url)
