"""Ticket rules. Supervisors may follow runs for readable tickets. Setup is admin only."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from accounts.roles import has_role, require_role
from core.concurrency import one_reading, reading_account
from core.grids import GridRequest, shown
from desk.selectors import staff_requests
from locations.models import locations_enabled
from taxonomy.choices import Priority

from . import engine, services
from .condition_sample import ConditionCheckForm
from .conditions import directory_conditions_available
from .forms import MoveForm, ReasonForm, RuleForm, TrialForm
from .models import Rule, RuleRevision
from .presentation import describe, step_summary

LIST = "Ticket rules"


def _setup():
    return Rule.objects.select_related(
        "current", "current__team", "current__table__current_version"
    )


def _rules(admin):
    if admin:
        return _setup()
    return Rule.objects.select_related("current").only(
        "current__name", "position", "retired", "placement"
    )


def _page(request, rows):
    grid = shown(request, GridRequest.parse(request.GET, {}, ""))
    return Paginator(rows, grid.per_page).get_page(grid.page_number)


@login_required
@require_safe
def rule_list(request):
    require_role(request.user, "supervisor")
    admin = has_role(request.user, "admin")
    try:
        rules = _page(
            request, _rules(admin).filter(placement=False).order_by("retired", "position", "pk")
        )
    except ValueError:
        return HttpResponseBadRequest("Choose a valid sort order and page size.")
    if admin:
        describe([rule.current for rule in rules], actor=request.user)
    return render(
        request,
        "routing/list.html",
        {
            "page_title": LIST,
            "rules": rules,
            "show_placement": admin and locations_enabled(),
            "admin": admin,
        },
    )


@transaction.non_atomic_requests
@login_required
@require_safe
def rule_detail(request, pk):
    # Keep the head, run list and revision history on one authorized reading.
    with one_reading():
        require_role(reading_account(request), "supervisor")
        return _detail(request, pk)


def _detail(request, pk):
    admin = has_role(request.user, "admin")
    rule = get_object_or_404(_rules(admin), pk=pk)
    runs = (
        rule.runs.filter(request__in=staff_requests(request.user))
        .select_related("request", "revision", "team", "table_version", "table_row")
        .only(
            "request__number",
            "revision__number",
            "created_at",
            "event",
            "matched",
            "outcome",
            "team__name",
            "priority",
            "table_version__number",
            "table_row__number",
            "noted",
            "notified",
        )
    )
    try:
        page = _page(request, runs)
    except ValueError:
        return HttpResponseBadRequest("Choose a valid sort order and page size.")
    history = []
    if admin:
        history = list(
            rule.revisions.select_related("actor", "team", "table__current_version").order_by(
                "number"
            )
        )
        describe([rule.current, *history], actor=request.user)
    return render(
        request,
        "routing/detail.html",
        {
            "page_title": rule.current.name,
            "rule": rule,
            "revision": rule.current,
            "admin": admin,
            "history": history,
            "can_edit": admin
            and not rule.placement
            and not rule.retired
            and directory_conditions_available(request.user, rule.current.conditions),
            "can_move": admin
            and not rule.placement
            and not rule.retired
            and Rule.objects.filter(placement=False, retired=False).exclude(pk=pk).exists(),
            "runs": page,
        },
    )


def _context(form, title, submit_label, rule=None):
    destination = reverse("routing:rule-list")
    crumbs = [(LIST, destination)]
    if rule:
        destination = reverse("routing:rule-detail", args=[rule.pk])
        crumbs.append((rule.current.name, destination))
    return {
        "page_title": title,
        "submit_label": submit_label,
        "form": form,
        "crumbs": [*crumbs, (title, None)],
        "cancel_url": destination,
        "rule": rule,
    }


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for key, errors in exc.message_dict.items():
            form.add_error(key if key in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _edit(request, rule=None):
    form = RuleForm(request, revision=rule.current if rule else None)
    context = _context(
        form,
        "Edit ticket rule" if rule else "New ticket rule",
        "Save changes" if rule else "Create ticket rule",
        rule,
    )
    preview = "preview" in request.POST
    # A reason belongs to publication. Keep its required marker on the next render.
    form.fields["reason"].required = not preview
    valid = form.is_valid()
    form.fields["reason"].required = True
    if valid:
        arguments = form.arguments()
        if preview:
            arguments.pop("expected_revision", None)
            draft = RuleRevision(**arguments)
            describe([draft], form.catalog, actor=request.user)
            context["preview"] = draft
        else:
            try:
                if rule:
                    saved = services.change_rule(actor=request.user, rule=rule, **arguments)
                else:
                    saved = services.create_rule(actor=request.user, **arguments)
            except ValidationError as exc:
                _errors(form, exc)
            else:
                messages.success(request, "Ticket rule saved.")
                return redirect("routing:rule-detail", pk=saved.pk)
    return render(request, "routing/edit.html", context)


@login_required
@require_POST
@never_cache
def rule_check(request):
    require_role(request.user, "admin")
    return JsonResponse(ConditionCheckForm(request).result())


@login_required
def rule_create(request):
    require_role(request.user, "admin")
    return _edit(request)


@login_required
def rule_change(request, pk):
    require_role(request.user, "admin")
    rule = get_object_or_404(_setup(), pk=pk, placement=False)
    if rule.retired and request.method != "POST":
        raise Http404
    if not directory_conditions_available(request.user, rule.current.conditions):
        raise Http404
    return _edit(request, rule)


@login_required
def rule_move(request, pk):
    require_role(request.user, "admin")
    rules = list(_setup().filter(placement=False, retired=False).order_by("position", "pk"))
    rule = next((item for item in rules if item.pk == pk), None)
    if not rule:
        if request.method != "POST":
            raise Http404
        rule = get_object_or_404(_setup(), pk=pk, placement=False)
    form = MoveForm(
        request.POST if request.method == "POST" else None,
        rules=rules,
        initial={
            "expected_revision": rule.current.number,
            "expected_order": services.ordering_key(rules),
            "position": rule.position,
        },
    )
    if form.is_valid():
        try:
            services.move_rule(actor=request.user, rule=rule, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Ticket rule moved.")
            return redirect("routing:rule-detail", pk=pk)
    return render(request, "routing/action.html", _context(form, "Move rule", "Move rule", rule))


@login_required
def rule_retire(request, pk):
    require_role(request.user, "admin")
    rule = get_object_or_404(_setup(), pk=pk, placement=False)
    if rule.retired and request.method != "POST":
        raise Http404
    form = ReasonForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_revision": rule.current.number},
    )
    if form.is_valid():
        try:
            services.retire_rule(actor=request.user, rule=rule, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Ticket rule retired.")
            return redirect("routing:rule-detail", pk=pk)
    context = _context(form, "Retire rule", "Retire rule", rule)
    context["destructive"] = True
    return render(request, "routing/action.html", context)


@login_required
@never_cache
def rule_try(request):
    require_role(request.user, "admin")
    form = TrialForm(request)
    context = _context(form, "Try rules", "Try rules")
    if form.is_valid():
        try:
            result = engine.try_rules(actor=request.user, **form.arguments())
        except ValidationError as exc:
            _errors(form, exc)
        else:
            context.update(
                decision=result,
                priority=Priority(result.priority).label if result.priority else "",
                steps=[step_summary(step, catalog=form.catalog) for step in result.steps],
            )
    return render(request, "routing/try.html", context)
