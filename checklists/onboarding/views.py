"""A client's onboarding register, individual checklists and step actions."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Case, Min, Q, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.concurrency import one_reading, reading_account
from core.history import read_history
from core.lists import list_response
from due.common import register_number
from nonconformance.forms import RevisionForm
from nonconformance.views import _drawn_in_reading, _errors

from ..services import _check_revision
from ..views import _today, form_methods
from . import forms, selectors, services
from .history import FAMILY

TITLE = "Onboarding"
INACTIVE = "You can only start a checklist for an active client organization."
INCOMPLETE = "Record a result for each step before finishing the checklist."


def _crumbs(client, run=None):
    crumbs = [
        ("Client organizations", reverse("clients:client-list")),
        (client.name, reverse("clients:client-detail", args=[client.pk])),
        (TITLE, reverse("checklists:onboarding-list", args=[client.pk])),
    ]
    if run:
        crumbs.append((run.number, reverse("checklists:onboarding-detail", args=[run.pk])))
    return crumbs


@login_required
@require_safe
@_drawn_in_reading
def register(request, pk):
    actor = request.user
    client = selectors.client_for(actor, pk)
    rows = (
        selectors.runs(actor)
        .filter(client=client)
        .annotate(
            reference=register_number("ONB-", "pk"),
            state=Case(
                When(closed_at=None, then=Value("open")),
                When(cancellation_reason="", then=Value("finished")),
                default=Value("cancelled"),
            ),
            next_due=Min("steps__due_on", filter=Q(steps__outcome="", closed_at=None)),
        )
    )
    return list_response(
        request,
        queryset=rows,
        columns={
            "number": "pk",
            "status": "state",
            "title": "title",
            "purpose": "purpose",
            "started": "created_at",
            "due": "next_due",
        },
        default_sort="-started",
        form_class=forms.RunFilter,
        search_fields=("reference", "title"),
        filter_fields={"status": "state", "purpose": "purpose"},
        inline=("status", "purpose"),
        placeholder="Checklist number or title",
        template="checklists/onboarding/list.html",
        title=TITLE,
        extra={
            "client": client,
            "can_manage": selectors.can_manage(actor, client),
            "today": _today(),
        },
    )


def _run(actor, pk, *, manager=False):
    run = get_object_or_404(
        selectors.runs(actor).select_related("client", "created_by", "closed_by"), pk=pk
    )
    if manager and not selectors.can_manage(actor, run.client):
        raise PermissionDenied
    return run


def _actions(actor, manager, run, step):
    if run.closed_at or not (manager or step.assignee_id == actor.pk):
        return []
    args = [run.pk, step.pk]
    result = "Correct result" if step.outcome else "Record result"
    actions = [(result, reverse("checklists:onboarding-record", args=args))]
    if manager and not step.outcome:
        actions.append(("Change assignment", reverse("checklists:onboarding-assign", args=args)))
    return actions


@login_required
@require_safe
@_drawn_in_reading
def detail(request, pk):
    actor = request.user
    run = _run(actor, pk)
    manager = selectors.can_manage(actor, run.client)
    steps = list(run.steps.select_related("assignee", "recorded_by"))
    pending = [step.due_on for step in steps if not step.outcome]
    return render(
        request,
        "checklists/onboarding/detail.html",
        {
            "page_title": run.number,
            "crumbs": _crumbs(run.client, run),
            "run": run,
            "can_manage": manager,
            "steps": [(step, _actions(actor, manager, run, step)) for step in steps],
            "recorded": len(steps) - len(pending),
            "next_due": min(pending) if pending and not run.closed_at else None,
            "today": _today(),
            "events": read_history(actor, FAMILY, run.pk).entries,
        },
    )


def _form_page(request, *, title, form, client=None, run=None, step=None, submit=None, **extra):
    client = run.client if run else client
    crumbs = _crumbs(client, run)
    return render(
        request,
        "checklists/onboarding/form.html",
        {
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": crumbs[-1][1],
            "submit_label": submit or title,
            "client": client,
            "run": run,
            "step": step,
            "keep_id": (step or run or client).pk,
            "no_required_note": not form.visible_fields() or extra.get("blocked"),
            "form": form,
            **extra,
        },
    )


def _edit(request, draw, service, success):
    """Recheck who can see the client and step before returning rejected input."""
    with one_reading():
        actor = reading_account(request)
        context = draw(actor, request.POST if request.method == "POST" else None)
        form = context["form"]
        if not form.is_bound or context.get("blocked"):
            return _form_page(request, **context)
        if not form.is_valid():
            # A first result can become a correction while the dialog is open.
            # Explain the changed record even if a newly required field is missing.
            if "expected_revision" in form.cleaned_data:
                try:
                    _check_revision(
                        context.get("run") or context["client"],
                        form.cleaned_data["expected_revision"],
                    )
                except ValidationError as error:
                    _errors(form, error)
            return _form_page(request, **context)
    target = {key: context[key] for key in ("client", "run", "step") if key in context}
    try:
        saved = service(actor=actor, **target, **form.cleaned_data)
    except ValidationError as error:
        with one_reading():
            context = draw(reading_account(request), request.POST)
            _errors(context["form"], error)
            return _form_page(request, **context)
    messages.success(request, success)
    return redirect("checklists:onboarding-detail", pk=saved.pk)


@login_required
@form_methods
def start(request, pk):
    def draw(actor, data):
        client = selectors.client_for(actor, pk)
        if not selectors.can_manage(actor, client):
            raise PermissionDenied
        return {
            "title": "Start checklist",
            "client": client,
            "form": forms.StartForm(
                data, actor=actor, client=client, initial={"expected_revision": client.revision}
            ),
            "blocked": "" if client.is_active else INACTIVE,
            "keep": "onboarding-start",
        }

    return _edit(request, draw, services.start, "Checklist started.")


def _closed(run):
    return "This checklist is already closed." if run.closed_at else ""


@login_required
@form_methods
def assign(request, pk, step_pk):
    def draw(actor, data):
        run = _run(actor, pk, manager=True)
        step = get_object_or_404(run.steps, pk=step_pk)
        initial = {
            "expected_revision": run.revision,
            "assignee": step.assignee_id,
            "due_on": step.due_on,
        }
        return {
            "title": "Change assignment",
            "submit": "Save assignment",
            "run": run,
            "step": step,
            "form": forms.ChangeAssignmentForm(
                data, actor=actor, client=run.client, initial=initial
            ),
            "blocked": _closed(run) or ("This step already has a result." if step.outcome else ""),
            "keep": "onboarding-assign",
        }

    return _edit(request, draw, services.assign, "Assignment changed.")


@login_required
@form_methods
def record(request, pk, step_pk):
    def draw(actor, data):
        run = _run(actor, pk)
        step = get_object_or_404(run.steps, pk=step_pk)
        if step.assignee_id != actor.pk and not selectors.can_manage(actor, run.client):
            raise PermissionDenied
        initial = {
            "expected_revision": run.revision,
            "outcome": step.outcome,
            "comment": step.comment,
        }
        form_class = forms.CorrectionForm if step.outcome else forms.ResultForm
        return {
            "title": "Correct result" if step.outcome else "Record result",
            "submit": "Save correction" if step.outcome else "Save result",
            "run": run,
            "step": step,
            "form": form_class(data, initial=initial),
            "blocked": _closed(run),
            "keep": "onboarding-record",
        }

    return _edit(request, draw, services.record, "Result saved.")


@login_required
@form_methods
def finish(request, pk):
    def draw(actor, data):
        run = _run(actor, pk, manager=True)
        steps = list(run.steps.all())
        return {
            "title": "Finish checklist",
            "run": run,
            "steps": steps,
            "form": RevisionForm(data, initial={"expected_revision": run.revision}),
            "blocked": _closed(run) or (INCOMPLETE if any(not s.outcome for s in steps) else ""),
        }

    return _edit(request, draw, services.finish, "Checklist finished.")


@login_required
@form_methods
def cancel(request, pk):
    def draw(actor, data):
        run = _run(actor, pk, manager=True)
        return {
            "title": "Cancel checklist",
            "run": run,
            "form": forms.CancelForm(data, initial={"expected_revision": run.revision}),
            "blocked": _closed(run),
            "destructive": True,
            "keep": "onboarding-cancel",
        }

    return _edit(request, draw, services.cancel, "Checklist cancelled.")
