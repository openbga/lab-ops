"""A meeting register for managers and a personal list of assigned follow-up actions."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Case, CharField, Count, Q, Value, When
from django.db.models.functions import Cast, Concat, Greatest, Length, LPad
from django.forms.models import model_to_dict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from core.forms import SearchFilter
from core.lists import list_response
from desk.report_forms import month_key
from nonconformance.views import _drawn_in_reading, _errors

from . import forms, selectors, services, summary
from .history import ACTION_FAMILY, ADAPTERS, REVIEW_FAMILY
from .models import Action

TITLE = "Management reviews"
form_methods = require_http_methods(["GET", "HEAD", "POST"])


def _today(now=None):
    return timezone.localdate(now, timezone.get_default_timezone())


def _number(prefix):
    key = Cast("pk", CharField())
    return Concat(Value(prefix), LPad(key, Greatest(Value(6), Length(key)), Value("0")))


@login_required
@require_safe
@_drawn_in_reading
def register(request, *, personal=False):
    actor = selectors.staff(request.user)
    manager = selectors.can_manage(actor)
    if personal or not manager:
        rows = (
            selectors.visible_actions(actor)
            .filter(owner=actor)
            .annotate(
                search_number=_number("MRA-"),
                state=Case(
                    When(completed_at__isnull=False, then=Value("completed")),
                    When(withdrawn_at__isnull=False, then=Value("withdrawn")),
                    default=Value("open"),
                ),
            )
        )
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "pk",
                "status": "state",
                "description": "description",
                "due_on": "due_on",
                "review": "review_id",
            },
            default_sort="due_on",
            form_class=forms.ActionFilter,
            search_fields=("search_number", "description"),
            filter_fields={"status": "state"},
            inline=("status",),
            template="management_reviews/my_actions.html",
            title=TITLE,
            placeholder="Action number or description",
            extra={"can_manage": manager, "today": _today()},
        )

    today = _today()
    pending = Q(actions__completed_at=None, actions__withdrawn_at=None)
    rows = selectors.visible_reviews(actor).annotate(
        search_number=_number("MR-"),
        open_count=Count("actions", filter=pending),
        overdue_count=Count("actions", filter=pending & Q(actions__due_on__lt=today)),
    )
    return list_response(
        request,
        queryset=rows,
        columns={
            "number": "pk",
            "title": "title",
            "held_on": "held_on",
            "starts_on": "starts_on",
            "ends_on": "ends_on",
            "open_actions": "open_count",
        },
        default_sort="-held_on",
        form_class=SearchFilter,
        search_fields=("search_number", "title"),
        filter_fields={},
        template="management_reviews/list.html",
        title=TITLE,
        placeholder="Review number or title",
    )


def _review(user, pk):
    return get_object_or_404(selectors.visible_reviews(user), pk=pk)


def _action(user, pk):
    return get_object_or_404(
        selectors.visible_actions(user).select_related("owner", "completed_by"), pk=pk
    )


def _url(record):
    name = "action-detail" if isinstance(record, Action) else "detail"
    return reverse(f"management_reviews:{name}", args=[record.pk])


def _crumbs(record=None, *, manager=True):
    register_url = reverse("management_reviews:list")
    crumbs = [(TITLE, None), ("Reviews", register_url)] if manager else [(TITLE, register_url)]
    if manager and isinstance(record, Action):
        review_url = reverse("management_reviews:detail", args=[record.review_id])
        crumbs.append((record.review_number, review_url))
    if record:
        crumbs.append((record.number, _url(record)))
    return crumbs


def _events(record):
    family = ACTION_FAMILY if isinstance(record, Action) else REVIEW_FAMILY
    return ADAPTERS[family].events(record).select_related("actor")


@login_required
@require_safe
@_drawn_in_reading
def detail(request, pk):
    review = _review(request.user, pk)
    now = timezone.now()
    today = _today(now)
    actions = list(review.actions.select_related("owner"))
    overdue = sum(row.status == "Open" and row.due_on < today for row in actions)
    return render(
        request,
        "management_reviews/detail.html",
        {
            "page_title": review.number,
            "crumbs": _crumbs(review),
            "review": review,
            "actions": actions,
            "overdue": overdue,
            "today": today,
            "as_of": now,
            "sections": summary.counts(request.user, review, now=now),
            "report_url": reverse("desk:reports", query={"month": month_key(review.ends_on)}),
            "events": _events(review),
            "toc": [
                ("meeting-heading", "Meeting"),
                ("follow-up-actions-heading", "Follow-up actions"),
                ("live-counts-heading", "Live counts"),
                ("history-heading", "History"),
            ],
        },
    )


@login_required
@require_safe
@_drawn_in_reading
def action_detail(request, pk):
    action = _action(request.user, pk)
    manager = selectors.can_manage(request.user)
    return render(
        request,
        "management_reviews/action_detail.html",
        {
            "page_title": action.number,
            "crumbs": _crumbs(action, manager=manager),
            "action": action,
            "today": _today(),
            "can_manage": manager,
            "events": _events(action) if manager else None,
        },
    )


def _form(
    request,
    form_class,
    save,
    *,
    title,
    success,
    record=None,
    manager=True,
    submit=None,
    destructive=False,
    initial=None,
):
    values = initial or {}
    target = {}
    if record:
        values["expected_revision"] = record.revision
        target["action" if isinstance(record, Action) else "review"] = record
    form = form_class(request.POST if request.method == "POST" else None, initial=values)
    if form.is_bound and form.is_valid():
        try:
            saved = save(actor=request.user, **target, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, success)
            return redirect(_url(saved))

    crumbs = _crumbs(record, manager=manager)
    return render(
        request,
        "management_reviews/form.html",
        {
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            "form": form,
            "record": record,
            "keep": f"mr-{request.resolver_match.url_name}",
            "cancel_url": crumbs[-1][1],
            "submit_label": submit or title,
            "destructive": destructive,
        },
    )


@login_required
@form_methods
@_drawn_in_reading
def create(request):
    selectors.require_manager(request.user)
    return _form(
        request,
        forms.ReviewForm,
        services.create_review,
        title="New management review",
        submit="Create review",
        success="Management review created.",
    )


@login_required
@form_methods
@_drawn_in_reading
def edit(request, pk):
    review = _review(request.user, pk)
    return _form(
        request,
        forms.CorrectReviewForm,
        services.update_review,
        record=review,
        initial=model_to_dict(review, fields=forms.ReviewForm.base_fields),
        title="Correct review",
        submit="Save changes",
        success="Review corrected.",
    )


@login_required
@form_methods
@_drawn_in_reading
def action_add(request, pk):
    return _form(
        request,
        forms.ActionForm,
        services.add_action,
        record=_review(request.user, pk),
        title="Add action",
        success="Action added.",
    )


def _closed(request, action):
    messages.info(request, "This action is no longer open.")
    return redirect(_url(action))


@login_required
@form_methods
@_drawn_in_reading
def action_edit(request, pk):
    selectors.require_manager(request.user)
    action = _action(request.user, pk)
    if action.status != "Open" and request.method != "POST":
        return _closed(request, action)
    return _form(
        request,
        forms.EditActionForm,
        services.update_action,
        record=action,
        initial=model_to_dict(action, fields=forms.ActionForm.base_fields),
        title="Edit action",
        submit="Save changes",
        success="Action updated.",
    )


@login_required
@form_methods
@_drawn_in_reading
def action_complete(request, pk):
    action = _action(request.user, pk)
    manager = selectors.can_manage(request.user)
    if action.completed_at:
        selectors.require_manager(request.user)
        return _form(
            request,
            forms.CorrectOutcomeForm,
            services.complete_action,
            record=action,
            initial={"outcome": action.outcome},
            title="Correct outcome",
            submit="Save changes",
            success="Outcome corrected.",
        )
    if action.withdrawn_at and request.method != "POST":
        return _closed(request, action)
    return _form(
        request,
        forms.CompleteActionForm,
        services.complete_action,
        record=action,
        manager=manager,
        title="Complete action",
        success="Action completed.",
    )


@login_required
@form_methods
@_drawn_in_reading
def action_withdraw(request, pk):
    selectors.require_manager(request.user)
    action = _action(request.user, pk)
    if action.status != "Open" and request.method != "POST":
        return _closed(request, action)
    return _form(
        request,
        forms.WithdrawActionForm,
        services.withdraw_action,
        record=action,
        title="Withdraw action",
        destructive=True,
        success="Action withdrawn.",
    )
