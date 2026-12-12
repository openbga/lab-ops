"""Restricted ticket email configuration and review pages."""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, Value, When
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from attachments import scanning
from core.concurrency import one_reading, reading_account
from core.lists import list_response

from . import policy, review
from .forms import DismissHeldForm, HeldFilter, MailboxForm, ReleaseHeldForm, category_label
from .intake import HOLD_REASONS
from .models import HeldMessage

SETTINGS_TITLE = "Ticket email"
HELD_TITLE = "Held email"
REVIEW_TITLE = "Review held email"
ROUTE_LABELS = {
    "webhook": "Signed SendGrid webhook",
    "pop3": "POP3 mailbox polling",
    "unavailable": "Unavailable",
}


def private_page(view):
    @wraps(view)
    def response_with_robots_header(*args, **kwargs):
        response = view(*args, **kwargs)
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response

    return never_cache(response_with_robots_header)


def _settings_reading(request):
    actor = reading_account(request)
    if not policy.can_manage(actor):
        raise PermissionDenied
    current = policy.mailbox()
    categories = (
        list(current.text_categories.select_related("parent")) if not current._state.adding else []
    )
    return current, categories


def _settings_facts(current, categories, route):
    return {
        "current": current,
        "route_label": ROUTE_LABELS[route],
        "category_name": category_label(current.category) if current.category_id else None,
        "text_category_names": [category_label(category) for category in categories],
    }


@private_page
@login_required
@require_safe
def settings(request):
    with one_reading():
        current, categories = _settings_reading(request)
        route = policy.inbound_route() or "unavailable"
        available = policy.available()
        return render(
            request,
            "ticket_mail/settings.html",
            {
                "page_title": SETTINGS_TITLE,
                **_settings_facts(current, categories, route),
                "route": route,
                "available": available,
                "route_changed": available and policy.route_changed(current),
                "operating": current.enabled and policy.active() is not None,
            },
        )


def _form_errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


@private_page
@login_required
@require_http_methods(["GET", "POST"])
def edit(request):
    if request.method == "POST" and not policy.can_manage(request.user):
        raise PermissionDenied
    available = policy.available()
    route = policy.inbound_route() or "unavailable"
    route_stamp = policy.route_stamp()
    if request.method == "POST":
        form = MailboxForm(request.POST, available=available, route_stamp=route_stamp)
        if form.is_valid():
            values = form.cleaned_data.copy()
            values.pop("expected_route")
            try:
                policy.save(actor=request.user, **values)
            except ValidationError as exc:
                if getattr(exc, "code", None) == "stale":
                    form.add_error(
                        None,
                        "Ticket email changed. Compare the current settings with your entries "
                        "before saving again.",
                    )
                else:
                    _form_errors(form, exc)
            else:
                messages.success(request, "Ticket email settings saved.")
                return redirect("ticket_mail:settings")

    with one_reading():
        current, categories = _settings_reading(request)
        if request.method == "GET":
            form = MailboxForm(
                available=available,
                route_stamp=route_stamp,
                initial={
                    "enabled": current.enabled,
                    "category": current.category_id,
                    "text_categories": [category.pk for category in categories],
                    "expected_revision": current.revision,
                },
            )
        else:
            # Keep the draft alongside the current settings and their concurrency checks.
            form.data = form.data.copy()
            form.data["expected_revision"] = str(current.revision)
            form.data["expected_route"] = route_stamp
            if form.errors.pop("expected_route", None):
                form.add_error(None, "Review the current incoming mail route before saving again.")
            if form.errors.pop("expected_revision", None):
                form.add_error(
                    None, "The revision was refreshed. Compare your changes before saving."
                )
        return render(
            request,
            "ticket_mail/settings_form.html",
            {
                "page_title": "Edit ticket email",
                **_settings_facts(current, categories, route),
                "available": available,
                "route_changed": available and policy.route_changed(current),
                "form": form,
                "cancel_url": reverse("ticket_mail:settings"),
            },
        )


@private_page
@login_required
@require_safe
def held(request):
    with transaction.atomic():
        pending = review.pending(request.user)
        reading_account(request)
        return list_response(
            request,
            queryset=pending.annotate(
                hold_reason=Case(
                    *(
                        When(receipt__reason=code, then=Value(label))
                        for code, label in HOLD_REASONS.items()
                    ),
                    default=Value("Other reason"),
                )
            ),
            columns={"email": "pk", "received": "receipt__received_at", "reason": "hold_reason"},
            default_sort="-received",
            form_class=HeldFilter,
            search_fields=(),
            filter_fields={"reason": "receipt__reason"},
            inline=("reason",),
            template="ticket_mail/held.html",
            title=HELD_TITLE,
        )


def _file_scans(item):
    """Reviewers see only numbered scan results, never the filenames or bytes."""
    files = item.files.only("pk", "message_id").order_by("pk")
    return [scanning.state(file) for file in scanning.with_scan_state(files)]


@private_page
@login_required
@require_safe
@transaction.atomic
def message(request, pk):
    try:
        item = review.read(actor=request.user, pk=pk)
    except HeldMessage.DoesNotExist as exc:
        raise Http404 from exc
    reading_account(request)
    oversized = item.receipt.reason == "oversized"
    scans = [] if oversized else _file_scans(item)
    return render(
        request,
        "ticket_mail/review.html",
        {
            "page_title": REVIEW_TITLE,
            "item": item,
            "scans": scans,
            "files_held": any(not scan.available for scan in scans),
            "hold_reason": HOLD_REASONS.get(item.receipt.reason, "Other reason"),
            "oversized": oversized,
        },
    )


@private_page
@login_required
@require_http_methods(["GET", "POST"])
def decide(request, pk, release):
    # The confirmation forms carry the decision and reason. Only the audited detail reads mail.
    actor = request.user
    if not policy.can_review(actor):
        raise PermissionDenied
    form_class = ReleaseHeldForm if release else DismissHeldForm
    form = form_class(request.POST if request.method == "POST" else None)
    title = "Release held email" if release else "Dismiss held email"
    if form.is_valid():
        try:
            review.decide(actor=actor, pk=pk, release=release, reason=form.cleaned_data["reason"])
        except HeldMessage.DoesNotExist as exc:
            raise Http404 from exc
        except ValidationError as exc:
            _form_errors(form, exc)
        else:
            messages.success(
                request, "Held email released." if release else "Held email dismissed."
            )
            return redirect("ticket_mail:held")

    with transaction.atomic():
        pending = review.pending(actor)
        reading_account(request)
        if request.method == "GET":
            item = get_object_or_404(pending, pk=pk)
        else:
            item = pending.filter(pk=pk).first()
            if item is None and not form.non_field_errors():
                form.add_error(None, "This email is no longer in the review queue.")
        scans = _file_scans(item) if release and item is not None else []
        can_submit = item is not None and (
            not release or (item.can_release and all(scan.available for scan in scans))
        )
        held_url = reverse("ticket_mail:held")
        review_url = reverse("ticket_mail:review", args=[pk]) if item else None
        crumbs = [(HELD_TITLE, held_url)]
        if review_url:
            crumbs.append((REVIEW_TITLE, review_url))
        crumbs.append((title, None))
        return render(
            request,
            "ticket_mail/decision_form.html",
            {
                "page_title": title,
                "submit_label": title,
                "form": form,
                "pk": pk,
                "release": release,
                "scans": scans,
                "can_submit": can_submit,
                "no_submit": not can_submit,
                "destructive": not release,
                "cancel_url": review_url or held_url,
                "crumbs": crumbs,
            },
        )
