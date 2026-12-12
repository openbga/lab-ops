"""The staff run list, schedule register and actions on one checklist."""

from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Value, When
from django.db.models.functions import Coalesce, Concat, NullIf, Trim
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from core import signing as core_signing
from core import signoffs
from core.concurrency import one_reading, reading_account
from core.lists import list_response
from core.lookups import staff_label
from due.common import register_number
from locations import quality
from nonconformance.views import _drawn_in_reading, _errors

from . import followups, forms, records, selectors, services, signing
from .models import ChecklistRun, Outcome

TITLE = "Checklists"
TEMPLATES = "Checklist templates"
form_methods = require_http_methods(["GET", "HEAD", "POST"])


def _today():
    return timezone.localdate(timezone=timezone.get_default_timezone())


def _assignment(prefix=""):
    person = prefix + "person__"
    return Coalesce(
        prefix + "team__name",
        NullIf(Trim(Concat(person + "first_name", Value(" "), person + "last_name")), Value("")),
        person + "username",
    )


@login_required
@require_safe
@_drawn_in_reading
def register(request):
    actor = selectors.staff(request.user)
    rows = (
        selectors.runs(actor)
        .select_related("template")
        .annotate(
            reference=register_number("RUN-", "pk"),
            assignee=_assignment("template__"),
            lab=Coalesce("template__laboratory__name", Value(quality.WHOLE)),
            state=Case(
                When(sign_off__isnull=False, then=Value("signed")),
                When(cancelled_at__isnull=False, then=Value("cancelled")),
                default=Value("open"),
            ),
            closed=Case(When(state="open", then=Value(False)), default=Value(True)),
        )
    )
    return list_response(
        request,
        queryset=rows,
        columns={
            "number": "pk",
            "status": "state",
            "title": "template__title",
            "due": ("closed", "due_on"),
            "assignee": "assignee",
            "laboratory": "lab",
        },
        default_sort="due",
        form_class=forms.RunFilter,
        search_fields=("reference", "template__title"),
        filter_fields={"status": "state"},
        inline=("status", "laboratory"),
        refine=lambda rows, data: quality.filter_laboratory(
            rows, data["laboratory"], field="template__laboratory"
        ),
        placeholder="Run number or title",
        template="checklists/list.html",
        title=TITLE,
        extra={"can_manage": selectors.can_manage(actor), "today": _today()},
    )


@login_required
@require_safe
@_drawn_in_reading
def templates(request):
    rows = selectors.templates(request.user).annotate(
        reference=register_number("CLT-", "pk"),
        assignee=_assignment(),
        lab=Coalesce("laboratory__name", Value(quality.WHOLE)),
        state=Case(When(retired_at=None, then=Value("active")), default=Value("retired")),
    )
    return list_response(
        request,
        queryset=rows,
        columns={
            "number": "pk",
            "status": "state",
            "title": "title",
            "frequency": "frequency",
            "first_due_on": "first_due_on",
            "assignee": "assignee",
            "laboratory": "lab",
        },
        default_sort="title",
        form_class=forms.TemplateFilter,
        search_fields=("reference", "title"),
        filter_fields={"status": "state", "frequency": "frequency"},
        inline=("status", "frequency", "laboratory"),
        refine=lambda rows, data: quality.filter_laboratory(rows, data["laboratory"]),
        placeholder="Template number or title",
        template="checklists/templates.html",
        title=TEMPLATES,
    )


def _template(actor, pk):
    return get_object_or_404(
        selectors.templates(actor).select_related(
            "person", "team", "laboratory", "retired_by", "created_by"
        ),
        pk=pk,
    )


def _run(actor, pk):
    return get_object_or_404(
        selectors.runs(selectors.staff(actor)).select_related(
            "template__person",
            "template__team",
            "template__laboratory",
            "sign_off",
            "cancelled_by",
            "created_by",
        ),
        pk=pk,
    )


def _crumbs(record=None):
    crumbs = [(TITLE, reverse("checklists:list"))]
    if isinstance(record, ChecklistRun):
        route = "checklists:detail"
    else:
        crumbs.append((TEMPLATES, reverse("checklists:templates")))
        route = "checklists:template"
    if record:
        crumbs.append((record.number, reverse(route, args=[record.pk])))
    return crumbs


def _facts(template):
    return {
        "schedule": template,
        "assignment": staff_label(template.person) if template.person_id else template.team.name,
        "laboratory": quality.label(template.laboratory),
    }


def _timeline(record, results):
    """Show each item and correction reason alongside its author in the record timeline."""
    if isinstance(record, ChecklistRun):
        yield "Run created", record.created_at, record.created_by, ""
        for result in results:
            verb = "corrected" if result.reason else "recorded"
            title = f"Item {result.position} {verb} · {result.get_outcome_display()}"
            yield title, result.recorded_at, result.recorded_by, result.reason
        if record.sign_off_id:
            yield "Run signed", record.sign_off.signed_at, None, ""
        if record.cancelled_at:
            yield "Run cancelled", record.cancelled_at, record.cancelled_by, record.cancel_reason
    else:
        yield "Template created", record.created_at, record.created_by, ""
        if record.retired_at:
            yield "Template retired", record.retired_at, record.retired_by, record.retirement_reason


def _record_context(actor, record, results=()):
    template = record.template if isinstance(record, ChecklistRun) else record
    document = None
    if template.document_id:
        document = selectors.documents(actor).filter(pk=template.document_id).first()
    return {
        **_facts(template),
        "page_title": record.number,
        "crumbs": _crumbs(record),
        "document": document,
        "today": _today(),
        "events": list(_timeline(record, results)),
    }


@login_required
@require_safe
@_drawn_in_reading
def template(request, pk):
    schedule = _template(request.user, pk)
    runs = selectors.runs(request.user).filter(template=schedule).order_by("-due_on")
    return render(
        request,
        "checklists/template.html",
        {
            **_record_context(request.user, schedule),
            "runs": Paginator(runs, 10).get_page(request.GET.get("runs")),
        },
    )


def _actions(run, position, result):
    actions = []
    if run.status == "Open":
        label = "Correct result" if result else "Record result"
        actions.append((label, reverse("checklists:result", args=[run.pk, position])))
    if result and result.can_ticket:
        actions.append(("Open ticket", reverse("checklists:ticket", args=[run.pk, result.pk])))
    if result and result.can_nonconformance:
        actions.append(
            ("Raise nonconformance", reverse("checklists:nonconformance", args=[run.pk, result.pk]))
        )
    return actions


@login_required
@require_safe
@_drawn_in_reading
def detail(request, pk):
    actor = request.user
    run = _run(actor, pk)
    results = list(run.results.select_related("recorded_by").order_by("pk"))
    latest = {row.position: row for row in results}
    followups.for_display(actor, run, results)
    previous_links = [row for row in results if row.has_followup and latest[row.position] != row]
    items = [
        (position, label, latest.get(position), _actions(run, position, latest.get(position)))
        for position, label in enumerate(run.template.items, 1)
    ]
    complete = len(latest) == len(items)
    return render(
        request,
        "checklists/detail.html",
        {
            **_record_context(actor, run, results),
            "run": run,
            "items": items,
            "has_actions": any(actions for _, _, _, actions in items),
            "recorded": len(latest),
            "failed": sum(row.outcome == Outcome.FAILED for row in latest.values()),
            "previous_links": previous_links,
            "can_manage": selectors.can_manage(actor),
            "complete": complete,
            "can_sign": complete and run.status == "Open" and bool(signing.preview(run, actor)),
            "intact": signing.intact(run) if run.sign_off_id else None,
        },
    )


def _form_page(
    request, *, title, form, record=None, submit=None, template="checklists/form.html", **extra
):
    crumbs = _crumbs(record)
    return render(
        request,
        template,
        {
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": crumbs[-1][1],
            "submit_label": submit or title,
            "record": record,
            "form": form,
            **extra,
        },
    )


def _edit(request, draw, save, success):
    """Draw a consistent form, then let the service recheck the change under its own locks."""
    with one_reading():
        actor = reading_account(request)
        context = draw(actor, request.POST if request.method == "POST" else None)
        form = context["form"]
        if (
            not form.is_bound
            or context.get("blocked")
            or context.get("no_submit")
            or not form.is_valid()
        ):
            return _form_page(request, **context)
    record = context.get("record")
    try:
        saved = save(actor, record, **form.cleaned_data)
    except ValidationError as error:
        with one_reading():
            context = draw(reading_account(request), request.POST)
            _errors(context["form"], error)
            return _form_page(request, **context)
    messages.success(request, success)
    return redirect(_crumbs(record or saved)[-1][1])


@login_required
@form_methods
def create(request):
    def draw(actor, data):
        selectors.require_manager(actor)
        return {
            "title": "New template",
            "submit": "Create template",
            "form": forms.TemplateForm(data, actor=actor),
            "keep": "checklist-create",
        }

    return _edit(
        request,
        draw,
        lambda actor, _, **data: services.create(actor=actor, **data),
        "Checklist template created.",
    )


@login_required
@form_methods
def retire(request, pk):
    def draw(actor, data):
        schedule = _template(actor, pk)
        return {
            "title": "Retire template",
            "record": schedule,
            "form": forms.RetireForm(data, initial={"expected_revision": schedule.revision}),
            "blocked": "This template has already been retired." if schedule.retired_at else "",
            "destructive": True,
            "keep": "checklist-retire",
        }

    return _edit(
        request,
        draw,
        lambda actor, record, **data: services.retire(actor=actor, template=record, **data),
        "Template retired. Existing runs keep their current status.",
    )


def _closed(run):
    return "" if run.status == "Open" else "This run is already signed or cancelled."


@login_required
@form_methods
def cancel(request, pk):
    def draw(actor, data):
        selectors.require_manager(actor)
        run = _run(actor, pk)
        return {
            "title": "Cancel run",
            "record": run,
            "form": forms.CancelForm(data, initial={"expected_revision": run.revision}),
            "blocked": _closed(run),
            "destructive": True,
            "keep": "checklist-cancel",
        }

    return _edit(
        request,
        draw,
        lambda actor, record, **data: records.cancel(actor=actor, run=record, **data),
        "Run cancelled.",
    )


@login_required
@form_methods
def result(request, pk, position):
    def draw(actor, data):
        run = _run(actor, pk)
        if not 1 <= position <= len(run.template.items):
            raise Http404
        current = run.results.filter(position=position).order_by("-pk").first()
        initial = {"expected_revision": run.revision}
        if current:
            initial.update(outcome=current.outcome, comment=current.comment)
        form_class = forms.CorrectionForm if current else forms.ResultForm
        return {
            "title": "Correct result" if current else "Record result",
            "submit": "Save correction" if current else "Save result",
            "record": run,
            "form": form_class(data, initial=initial),
            "position": position,
            "item": run.template.items[position - 1],
            "blocked": _closed(run),
            "keep": f"checklist-item-{position}",
        }

    def save(actor, run, **data):
        return records.record_result(actor=actor, run=run, position=position, **data)

    return _edit(request, draw, save, "Result saved.")


def _signature_form(request, pk):
    actor = reading_account(request)
    run = _run(actor, pk)
    preview = signing.preview(run, actor)
    initial = {
        "expected_revision": run.revision,
        "shown_digest": preview["digest"] if preview else "",
    }
    data = request.POST if request.method == "POST" else None
    form = forms.SignForm(data, request=request, initial=initial)
    blocked = _closed(run)
    if preview:
        form.bind_history(signing.KIND, run.pk)
        # Keep the signed facts separate from the display labels and local times.
        items = [
            {
                **item,
                "display": Outcome(item["outcome"]).label,
                "author": preview["authors"][item["recorded_by_id"]],
                "when": datetime.fromisoformat(item["recorded_at"]),
            }
            for item in preview["facts"]["items"]
        ]
        if data is not None and any(data.get(k) != str(v) for k, v in initial.items()):
            form.add_error(None, "The run changed. Review the current results before signing.")
            form.data = form.data.copy()
            for key, value in initial.items():
                form.data[key] = str(value)
    elif not blocked:
        blocked = (
            "Every item needs a result and the signer must meet the laboratory’s signing policy."
        )
    return {
        **_facts(run.template),
        "title": "Sign run",
        "record": run,
        "form": form,
        "preview": preview,
        "blocked": blocked,
        "signer": f"{staff_label(actor)} · {signoffs.roles_label(actor)}",
        "items": items if preview else [],
    }


@transaction.non_atomic_requests
@login_required
@form_methods
def sign(request, pk):
    try:
        with one_reading():
            context = _signature_form(request, pk)
            form = context["form"]
            if request.method != "POST":
                return _form_page(request, **context)
            if context["blocked"] or not form.is_valid():
                response = _form_page(request, **context)
                form.refused()
                return response
    except PermissionDenied, Http404:
        if request.method == "POST":
            core_signing.refused(request, signing.KIND)
        raise

    if form.check_signing():
        try:
            signing.sign(
                actor=request.user,
                run=context["record"],
                expected_revision=form.cleaned_data["expected_revision"],
                shown_digest=form.cleaned_data["shown_digest"],
                proof=form.proof,
                request_ref=getattr(request, "request_id", "") or "",
            )
        except ValidationError as error:
            _errors(form, error)
        else:
            messages.success(request, "Run signed.")
            return redirect("checklists:detail", pk=pk)

    with one_reading():
        context = _signature_form(request, pk)
        if not context["blocked"]:
            _errors(context["form"], ValidationError(form.errors.as_data()))
        return _form_page(request, **context)
