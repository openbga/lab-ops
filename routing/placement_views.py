"""Administrator setup and a read-only trial of the intake placement rules."""

import secrets

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading, reading_account
from core.grids import GridRequest, active_filters, shown
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory

from . import placement
from . import placement_import as imports
from .conditions import describe_conditions
from .forms import ReasonForm
from .placement_forms import ConfirmForm, PlacementFilter, PlacementForm, TrialForm, UploadForm
from .presentation import step_summary
from .views import _errors

TITLE = "Placement rules"
PREVIEW_MINUTES = 15


@transaction.non_atomic_requests
@login_required
@never_cache
@require_safe
def placement_list(request):
    with one_reading():
        directory = placement.directory(reading_account(request))
        try:
            grid = GridRequest.parse(request.GET, {}, "")
        except ValueError:
            return HttpResponseBadRequest("Choose a valid sort order and page size.")
        form = PlacementFilter(request.GET)
        rows = []
        review_count = 0
        if form.is_valid():
            shown(request, grid)
            rules = list(placement.rules())
            # Evaluate the whole published order before search, filters or pagination.
            warnings = placement.warnings(rules, directory)
            status = form.cleaned_data["status"]
            query = form.cleaned_data["q"].casefold()
            if not status and not query:
                review_count = len(warnings)
            for rule in rules:
                rule.warning = warnings.get(rule.pk)
                if (
                    (status == "active" and rule.retired)
                    or (status == "retired" and not rule.retired)
                    or (status == "review" and not rule.warning)
                ):
                    continue
                team = rule.current.team
                if query and not any(
                    query in text.casefold()
                    for text in (rule.current.name, team.name, team.laboratory.name)
                ):
                    continue
                rows.append(rule)
        page = Paginator(rows, grid.per_page).get_page(grid.page_number)
        for rule in page:
            rule.criteria = describe_conditions(rule.current.conditions, directory.catalog)
        return render(
            request,
            "routing/placement_list.html",
            {
                "page_title": TITLE,
                "rules": page,
                "review_count": review_count,
                "filter_form": form,
                "q": grid.query,
                "inline": [form["status"]],
                "active_filters": active_filters(request, form),
            },
        )


def _context(title, form, rule=None):
    destination = reverse("routing:placement-list")
    crumbs = [(TITLE, destination)]
    if rule:
        crumbs.append((rule.current.name, reverse("routing:rule-detail", args=[rule.pk])))
    return {
        "page_title": title,
        "form": form,
        "rule": rule,
        "crumbs": [*crumbs, (title, None)],
        "cancel_url": destination,
    }


def _rule(request, pk):
    rule = get_object_or_404(placement.rules(), pk=pk)
    if rule.retired and request.method != "POST":
        raise Http404
    return rule


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def placement_create(request):
    return _edit(request)


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def placement_change(request, pk):
    return _edit(request, pk)


def _edit(request, pk=None):
    directory = placement.directory(request.user)
    rule = _rule(request, pk) if pk is not None else None
    form = PlacementForm(
        request.POST if request.method == "POST" else None,
        directory=directory,
        revision=rule.current if rule else None,
    )
    if form.is_valid():
        try:
            placement.save(
                actor=request.user,
                definition=form.definition(),
                rule=rule,
                reason=form.cleaned_data["reason"],
                expected_revision=form.cleaned_data.get("expected_revision"),
            )
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Placement rule saved.")
            return redirect("routing:placement-list")
    title = "Edit placement rule" if rule else "New placement rule"
    context = _context(title, form, rule)
    context["submit_label"] = "Save changes" if rule else "Create placement rule"
    if rule and str(rule.current.team_id) not in directory.teams:
        form.fields["team"].help_text = "The previous destination is inactive. Choose a new team."
    return render(request, "routing/placement_form.html", context)


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def placement_retire(request, pk):
    placement.directory(request.user)
    rule = _rule(request, pk)
    form = ReasonForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_revision": rule.current.number},
    )
    if form.is_valid():
        try:
            placement.retire(actor=request.user, rule=rule, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Placement rule retired.")
            return redirect("routing:placement-list")
    context = _context("Retire placement rule", form, rule)
    context.update(destructive=True, submit_label="Retire placement rule")
    return render(request, "routing/action.html", context)


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def placement_try(request):
    directory = placement.directory(request.user)
    form = TrialForm(request.POST if request.method == "POST" else None, directory=directory)
    context = _context("Try placement", form)
    if form.is_valid():
        try:
            result = placement.trial(actor=request.user, **form.arguments())
        except ValidationError as exc:
            _errors(form, exc)
        else:
            category = directory.categories[form.cleaned_data["category"]]
            region = directory.regions.get(form.cleaned_data["country"])
            context.update(
                decision=result,
                priority=Priority(result.priority).label if result.priority else "",
                region=directory.catalog["region"].display(region) if region else "",
                source=next((s.revision for s in reversed(result.steps) if s.team), None),
                category_team=result.team and category.default_team_id == result.team.pk,
                steps=[step_summary(step) for step in result.steps],
            )
    return render(request, "routing/placement_try.html", context)


def _confirm(request, key):
    form = ConfirmForm(request.POST)
    valid = form.is_valid()
    token = form.cleaned_data.get("token", "")
    pending = cache.get(key)
    if not pending or not constant_time_compare(pending[0], token):
        raise ValidationError("This preview is no longer available. Choose the file again.")
    _, content, digest = pending
    if not valid:
        # Rebuild rather than redisplay a saved answer that may now be protected.
        preview = imports.preview(actor=request.user, content=content)
        if not constant_time_compare(preview.digest, digest):
            raise ValidationError(imports.STALE)
        return _upload_page(request, form, preview)
    count = imports.publish(
        actor=request.user, content=content, digest=digest, reason=form.cleaned_data["reason"]
    )
    cache.delete(key)
    messages.success(request, f"Imported {count} placement rule{'s' if count != 1 else ''}.")
    return redirect("routing:placement-list")


def _reference(directory):
    # Stable CSV identifiers do not follow a rename of a team, category or form.
    return {
        "Team": [(t.slug, f"{t.name} · {t.laboratory}") for t in directory.teams.values()],
        "Category": [
            (directory.categories[pk].key, label)
            for pk, label in directory.catalog["category"].choices
        ],
        "Group": RequestCategory.objects.filter(parent=None, is_active=True).values_list(
            "key", "name"
        ),
        "Field": [
            (code, directory.catalog[key].label) for code, key in directory.field_keys.items()
        ],
    }


def _upload_page(request, form, preview=None, *, directory=None, errors=()):
    context = _context("Import placement rules", form)
    context.update(
        preview=preview,
        preview_minutes=PREVIEW_MINUTES,
        columns=",".join(imports.COLUMNS),
        reference=_reference(directory) if directory else None,
        errors=errors,
    )
    return render(request, "routing/placement_import.html", context)


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def placement_import(request):
    directory = placement.directory(request.user)
    if request.method != "POST":
        return _upload_page(request, UploadForm(), directory=directory)
    key = f"placement-preview:{request.user.pk}:{request.session.session_key}"
    if request.POST.get("step") == "confirm":
        try:
            return _confirm(request, key)
        except ValidationError as exc:
            form = UploadForm(initial={"reason": request.POST.get("reason", "")[:1000]})
            return _upload_page(request, form, directory=directory, errors=exc.messages)

    form = UploadForm(request.POST, request.FILES)
    if form.is_valid():
        content = form.cleaned_data["file"]
        try:
            preview = imports.preview(actor=request.user, content=content)
        except ValidationError as exc:
            form.add_error("file", exc)
        else:
            token = secrets.token_urlsafe(24)
            cache.set(key, (token, content, preview.digest), timeout=PREVIEW_MINUTES * 60)
            confirm = ConfirmForm(initial={"token": token, "reason": form.cleaned_data["reason"]})
            return _upload_page(request, confirm, preview)
    return _upload_page(request, form, directory=directory)
