"""Administration of a connected system's registered receivers."""

from urllib.parse import urlsplit

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading, reading_account
from core.models import AuditEvent
from core.modules import is_enabled
from inbound import services as inbound
from inbound.admin_lookups import require_admin_setup
from inbound.models import Connection

from . import services
from .destinations import destinations
from .forms import WebhookForm
from .models import Delivery, Event, Subscription

TITLE = "Outbound webhooks"


def _connection(request, system_id):
    require_admin_setup(reading_account(request))
    return get_object_or_404(
        Connection.objects.select_related("system", "account"), system_id=system_id
    )


def _blocked(connection):
    if not inbound.eligible(connection.system):
        return (
            "Activate the system and set its kind to OpenBGA product or Other in External systems."
        )
    if not inbound.machine_account(connection.account):
        return "The system account can no longer act for this connection."
    return ""


def _crumbs(system, action=None):
    trail = [
        ("External systems", reverse("links:system-list")),
        ("Inbound API", reverse("inbound_admin:index")),
        (system.name, reverse("inbound_admin:detail", args=[system.pk])),
    ]
    if action:
        return [*trail, (TITLE, reverse("webhooks:detail", args=[system.pk])), (action, None)]
    return [*trail, (TITLE, None)]


def _event_labels(events):
    return [event.label for event in Event if event in events]


def _receiver(destination, url, subscription, blocked):
    events = subscription.events if subscription else []
    if not url or blocked:
        status, tone = "Unavailable", "warning"
    elif events and subscription.url != url:
        status, tone = "Address changed", "warning"
    elif events:
        status, tone = "Active", "success"
    elif subscription:
        status, tone = "Stopped", "neutral"
    else:
        status, tone = "Available", "info"
    return {
        "destination": destination,
        "host": urlsplit(url).hostname,
        "status": status,
        "tone": tone,
        "events": _event_labels(events),
        "can_configure": bool(url and not blocked),
    }


def _history(subscriptions):
    history = list(
        AuditEvent.objects.filter(
            object_type=Subscription._meta.label_lower,
            object_id__in=[str(sub.pk) for sub in subscriptions],
            action="webhooks.configured",
        ).select_related("actor")
    )
    for entry in history:
        before = entry.before.get("events", [])
        after = entry.after["events"]
        if not after:
            entry.title = "Stopped webhook"
        elif not before:
            entry.title = "Registered webhook"
        elif entry.before.get("url_digest") != entry.after.get("url_digest"):
            entry.title = "Approved changed address"
        else:
            entry.title = "Edited webhook"
        entry.title = f"{entry.title} for {entry.after['destination']}"
        if before != after:
            entry.changes = [
                (
                    "Events",
                    ", ".join(_event_labels(before)) or "None",
                    ", ".join(_event_labels(after)) or "None",
                )
            ]
    return history


@transaction.non_atomic_requests
@login_required
@require_safe
def detail(request, system_id):
    with one_reading():
        connection = _connection(request, system_id)
        blocked = _blocked(connection)
        available = destinations(connection.system.key)
        subscriptions = {sub.destination: sub for sub in connection.subscriptions.all()}
        receivers = [
            _receiver(name, available.get(name, ""), subscriptions.get(name), blocked)
            for name in sorted(available.keys() | subscriptions.keys())
        ]
        deliveries = (
            Delivery.objects.filter(subscription__connection=connection)
            .select_related("subscription")
            .only(
                "subscription__destination",
                "event",
                "created_at",
                "state",
                "attempts",
                "next_attempt_at",
                "last_error",
            )
            .order_by("-created_at", "-pk")[:20]
        )
        return render(
            request,
            "webhooks/detail.html",
            {
                "page_title": TITLE,
                "crumbs": _crumbs(connection.system),
                "system": connection.system,
                "blocked": blocked,
                "receivers": receivers,
                "active_count": sum(row["status"] == "Active" for row in receivers),
                "deliveries": deliveries,
                "history": _history(subscriptions.values()),
            },
        )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def configure(request, system_id, destination, stop=False):
    with transaction.atomic() if request.method == "POST" else one_reading():
        connection = _connection(request, system_id)
        subscription = connection.subscriptions.filter(destination=destination).first()
        registered = bool(subscription and subscription.events)
        url = destinations(connection.system.key).get(destination, "")
        if (stop and not registered) or (not subscription and not url):
            raise Http404

        if stop:
            title, success = "Stop webhook", "Webhook stopped."
            url = subscription.url
            blocked = ""
        elif registered:
            title, success = "Edit webhook", "Webhook saved."
        else:
            title, success = "Register webhook", "Webhook registered."
        if not stop:
            blocked = _blocked(connection) or (
                "" if url else "The receiver is no longer available."
            )

        form = WebhookForm(
            request.POST if request.method == "POST" else None,
            connection=connection,
            destination=destination,
            url=url,
            subscription=subscription,
            stop=stop,
        )
        detail_url = reverse("webhooks:detail", args=[system_id])
        if not blocked and form.is_valid():
            try:
                services.configure(
                    actor=request.user,
                    connection_id=connection.pk,
                    destination=destination,
                    expected_revision=form.revision,
                    expected_url=url,
                    events=form.cleaned_data.get("events", []),
                    reason=form.cleaned_data["reason"],
                )
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, success)
                return redirect(detail_url)

        return render(
            request,
            "webhooks/form.html",
            {
                "page_title": title,
                "crumbs": _crumbs(connection.system, title),
                "system": connection.system,
                "destination": destination,
                "host": urlsplit(url).hostname,
                "address_changed": registered and url and subscription.url != url,
                "registered": registered,
                "stop": stop,
                "quality_enabled": is_enabled("nonconformance"),
                "blocked": blocked,
                "form": form,
                "submit_label": "Save changes" if registered and not stop else title,
                "cancel_url": detail_url,
            },
        )
