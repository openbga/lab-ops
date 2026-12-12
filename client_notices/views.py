"""The client notice list, audience review and record for staff authorized across all regions."""

import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from continuity import selectors as continuity
from core import modules
from core.concurrency import one_reading, reading_account
from core.grids import GridRequest, active_filters, shown
from core.lookups import search

from . import selectors, services
from .follow_up import prepare_follow_ups
from .forms import (
    NoticeFilterForm,
    NoticeForm,
    PostNoticeForm,
    RecipientFilterForm,
    WithdrawNoticeForm,
)
from .models import Recipient

NOTICE_COLUMNS = {
    "notice": "pk",
    "state": "state",
    "starts_on": "starts_on",
    "ends_on": "ends_on",
    "recipients": "recipient_count",
}
RECIPIENT_COLUMNS = {
    "account": "user__username",
    "organization": "client__name",
    "acknowledgement": "acknowledgement__acknowledged_at",
}
STATE_TONES = {
    "Scheduled": "progress",
    "Active": "success",
    "Expired": "neutral",
    "Withdrawn": "danger",
}
PREVIEW_ROWS = 25


def _page(request, queryset, form, *, columns, default_sort):
    try:
        grid = GridRequest.parse(request.GET, columns, default_sort)
    except ValueError:  # the bound page-size field reports the invalid selection
        grid = GridRequest.parse({}, columns, default_sort)
    if form.is_valid():
        chips = active_filters(request, form)
        shown(request, grid)
    else:
        queryset = queryset.none()
        chips = []
    return {
        "page_obj": grid.page(queryset, columns),
        "filter_form": form,
        "active_filters": chips,
        "filtered": bool(chips),
        "sort": grid.sort,
    }


@login_required
@never_cache
@require_safe
def notice_list(request):
    with one_reading():
        actor = reading_account(request)
        selectors.require_manager(actor)
        queryset = selectors.with_status(selectors.staff_notices(actor))
        form = NoticeFilterForm(request.GET)
        if form.is_valid():
            if query := form.cleaned_data["q"]:
                matches = Q(title__icontains=query)
                if number := re.fullmatch(r"CN-([0-9]{1,19})", query, re.IGNORECASE):
                    matches |= Q(pk=int(number[1]))
                queryset = queryset.filter(matches)
            if state := form.cleaned_data["state"]:
                queryset = queryset.filter(state=state)

        context = _page(request, queryset, form, columns=NOTICE_COLUMNS, default_sort="-notice")
        page = context["page_obj"]
        totals = dict(
            Recipient.objects.filter(
                notice_id__in=[notice.pk for notice in page], acknowledgement__isnull=False
            )
            .values("notice_id")
            .annotate(acknowledged=Count("pk"))
            .values_list("notice_id", "acknowledged")
        )
        for notice in page:
            notice.state_tone = STATE_TONES[notice.state]
            notice.acknowledged_count = totals.get(notice.pk, 0)
        return render(
            request,
            "client_notices/list.html",
            {"page_title": "Client notices", "inline": [form["state"]], **context},
        )


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def notice_create(request):
    actor = reading_account(request)
    form = NoticeForm(request.POST if request.method == "POST" else None, actor=actor)
    if request.method == "POST" and request.POST.get("step") != "edit" and form.is_valid():
        post_form = PostNoticeForm(request.POST) if "token" in request.POST else None
        if post_form is not None:
            if post_form.is_valid():
                try:
                    notice = services.publish(
                        actor, token=post_form.cleaned_data["token"], **form.notice_values()
                    )
                except ValidationError as exc:
                    form.add_error(None, exc)
                else:
                    messages.success(request, "Client notice posted.")
                    return redirect("client_notices:detail", pk=notice.pk)
            else:
                form.add_error(None, "Review the notice and its audience before posting.")
        else:
            try:
                preview = services.preview(actor, **form.notice_values())
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return render(
                    request,
                    "client_notices/review.html",
                    {
                        "page_title": "Review notice",
                        "form": form,
                        "confirmation": PostNoticeForm(initial={"token": preview.token}),
                        "notice": preview.notice,
                        "targets": preview.targets,
                        "recipients": preview.recipients[:PREVIEW_ROWS],
                        "recipient_count": len(preview.recipients),
                    },
                )
    return render(
        request,
        "client_notices/create.html",
        {"page_title": "New client notice", "form": form},
    )


def _staff_history(notice):
    events = [{"title": "Notice posted", "actor": notice.posted_by, "at": notice.posted_at}]
    if withdrawal := getattr(notice, "withdrawal", None):
        events.append(
            {
                "title": "Notice withdrawn",
                "actor": withdrawal.withdrawn_by,
                "at": withdrawal.withdrawn_at,
                "reason": withdrawal.reason,
            }
        )
    return events


def _disruptions(actor, notice):
    if not modules.is_enabled("continuity") or not continuity.can_manage(actor):
        return None
    records = continuity.disruptions(actor).filter(notice=notice)
    return {
        "count": records.count(),
        "recent": records.order_by("-started_at", "-pk")[:5],
    }


@login_required
@never_cache
@require_safe
def notice_detail(request, pk):
    with one_reading():
        actor = reading_account(request)
        selectors.require_manager(actor)
        notice = get_object_or_404(selectors.with_status(selectors.staff_notices(actor)), pk=pk)
        rows = notice.recipients.select_related("client", "user", "acknowledgement")
        acknowledged_count = rows.filter(acknowledgement__isnull=False).count()
        filter_form = RecipientFilterForm(
            request.GET, acknowledgeable=notice.requires_acknowledgement
        )
        if filter_form.is_valid():
            filters = filter_form.cleaned_data
            if query := filters["q"]:
                rows = search(
                    rows,
                    ("user__username", "user__first_name", "user__last_name", "client__name"),
                    query,
                )
            if acknowledgement := filters.get("acknowledgement"):
                rows = rows.filter(acknowledgement__isnull=acknowledgement == "no")
        context = _page(
            request, rows, filter_form, columns=RECIPIENT_COLUMNS, default_sort="account"
        )
        prepare_follow_ups(actor, context["page_obj"])
        return render(
            request,
            "client_notices/detail.html",
            {
                **context,
                "page_title": notice.number,
                "notice": notice,
                "state_tone": STATE_TONES[notice.state],
                "can_withdraw": notice.state in {"Active", "Scheduled"},
                "inline": [filter_form["acknowledgement"]]
                if notice.requires_acknowledgement
                else [],
                "acknowledged_count": acknowledged_count,
                "history": _staff_history(notice),
                "disruptions": _disruptions(actor, notice),
            },
        )


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def notice_withdraw(request, pk):
    actor = reading_account(request)
    selectors.require_manager(actor)
    queryset = selectors.with_status(selectors.staff_notices(actor))
    notice = get_object_or_404(queryset, pk=pk)
    form = WithdrawNoticeForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            services.withdraw(actor, notice, reason=form.cleaned_data["reason"])
        except ValidationError as exc:
            form.add_error(None, exc)
            notice = get_object_or_404(queryset, pk=pk)
        else:
            messages.success(request, "Client notice withdrawn.")
            return redirect("client_notices:detail", pk=notice.pk)
    return render(
        request,
        "client_notices/withdraw.html",
        {
            "page_title": "Withdraw notice",
            "notice": notice,
            "notice_url": reverse("client_notices:detail", args=[notice.pk]),
            "can_withdraw": notice.state in {"Active", "Scheduled"},
            "form": form,
        },
    )
