"""Staff competency and task authorization pages alongside the training register."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Case, F, IntegerField, Value, When
from django.db.models.functions import Lower
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading, reading_account
from core.forms import GroupedForm
from core.grids import GridRequest, active_filters, shown
from core.ids import whole_number
from core.lists import narrow, toolbar_context
from core.modules import module_view
from documents.services import add_months, laboratory_today
from training import selectors as training_selectors
from training.policies import MODULE, may_manage, reader

from . import forms, selectors, services
from .models import MAX_ELEMENTS, Assessment, Authorization, Outcome

TITLE = "Competency and task authorization"
NAMESPACE = "training:competence"
INELIGIBLE = "This staff member is no longer eligible for new records."
STALE = (
    "This record changed after you opened it. Your entries were kept. "
    "Open the current record to compare before trying again."
)
ASSESSMENT_STATUSES = {
    Outcome.PASS: "success",
    Outcome.FURTHER_WORK: "warning",
    "Voided": "neutral",
}
AUTHORIZATION_STATUSES = {"Active": "success", "Withdrawn": "neutral"}
ELEMENT_PREFIX = "elements"
COLUMNS = {"label": "sort_label", "staff": "sort_staff", "kind": "kind", "date": "event_day"}


def _url(name, *args):
    return reverse(f"{NAMESPACE}:{name}", args=args)


def _register_rows(queryset, kind, data):
    if data["person"]:
        queryset = queryset.filter(record__person=data["person"])
    if kind == forms.ASSESSMENT:
        label, day, interval = "record__area", "assessed_on", F("repeat_months")
        status = Case(When(voided=True, then=Value("Voided")), default=F("outcome"))
    else:
        label, day, interval = (
            "record__task",
            "granted_on",
            Value(None, output_field=IntegerField()),
        )
        status = Case(
            When(withdrawal__isnull=False, then=Value("Withdrawn")), default=Value("Active")
        )
    return (
        narrow(queryset, data, search_fields=(label, "name"))
        .order_by()
        .values(
            "record_id",
            "name",
            label=F(label),
            sort_label=Lower(label),
            sort_staff=Lower("name"),
            kind=Value(kind),
            status=status,
            event_day=F(day),
            interval=interval,
        )
    )


@module_view(MODULE)
@login_required
@require_safe
def register(request):
    try:
        grid = GridRequest.parse(request.GET, COLUMNS, "-date")
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    with one_reading():
        user = reading_account(request)
        qs = {
            forms.ASSESSMENT: selectors.assessments(user),
            forms.AUTHORIZATION: selectors.authorizations(user),
        }
        params = request.GET.copy()
        params["q"] = grid.query
        form = forms.RegisterFilter(params, people=training_selectors.people(user))
        rows = []
        if form.is_valid():
            data = form.cleaned_data
            kinds = [data["kind"]] if data["kind"] else qs
            left, *right = [_register_rows(qs[kind], kind, data) for kind in kinds]
            combined = left.union(*right, all=True) if right else left
            field = COLUMNS[grid.sort.removeprefix("-")]
            if grid.sort.startswith("-"):
                field = f"-{field}"
            rows = combined.order_by(field, "kind", "record_id")
            shown(request, grid)
        page = Paginator(rows, grid.per_page).get_page(grid.page_number)
        kinds = dict(forms.RECORD_TYPES)
        for row in page:
            kind = row["kind"]
            status = row["status"]
            row.update(kind_label=kinds[kind], detail_url=_url(kind, row["record_id"]))
            if kind == forms.ASSESSMENT:
                row.update(
                    tone=ASSESSMENT_STATUSES[status],
                    status=dict(Outcome.choices).get(status, status),
                )
                if status != "Voided":
                    row["due"] = add_months(row["event_day"], row["interval"])
            else:
                row["tone"] = AUTHORIZATION_STATUSES[status]
        chips = active_filters(request, form)
        return render(
            request,
            "training/competence/register.html",
            {
                "page_title": TITLE,
                "manage": may_manage(user),
                "page_obj": page,
                "q": grid.query,
                "sort": grid.sort,
                "per_page": grid.per_page,
                "filter_form": form,
                "active_filters": chips,
                "filter_error": "Clear the staff member filter to continue."
                if form.errors.get("person")
                else "",
                **toolbar_context(
                    form, chips, inline=("kind",), placeholder="Area, task or staff member"
                ),
            },
        )


@dataclass(frozen=True)
class HistoryEntry:
    title: str
    at: datetime
    actor: str
    reason: str = ""
    detail: str = ""
    changes: tuple = ()


def _assessment_facts(entry):
    fields = {
        "Staff member": entry.name,
        "Assessment date": entry.assessed_on.isoformat(),
        "Assessor name": entry.assessor,
        "Assessor role": entry.assessor_role,
        "Outcome": entry.get_outcome_display(),
        "Repeat interval": f"{entry.repeat_months} months",
        "Next due": entry.next_on.isoformat() if entry.next_on else "",
        "Note": entry.note,
    }
    fields.update(
        {
            f"Element {element.name}": f"{element.assessed_on.isoformat()} · {element.method}"
            for element in entry.elements.all()
        }
    )
    return fields


def _assessment_history(entries):
    events = []
    before = {}
    for entry in reversed(entries):
        after = _assessment_facts(entry)
        if entry.voided:
            title = "Assessment voided"
        elif entry.reason:
            title = "Assessment corrected"
        elif before:
            title = "Reassessment recorded"
        else:
            title = "Assessment recorded"
        changes = tuple(
            (label, before.get(label), after.get(label))
            for label in dict.fromkeys((*before, *after))
            if before and before.get(label) != after.get(label)
        )
        events.append(
            HistoryEntry(
                title, entry.recorded_at, entry.recorded_name, entry.reason, changes=changes
            )
        )
        before = after
    return events


def _authorization_history(entries):
    events = []
    for entry in reversed(entries):
        events.append(
            HistoryEntry(
                "Authorization granted" if entry.number == 1 else "Authorization regranted",
                entry.recorded_at,
                entry.recorded_name,
                entry.note,
                f"{entry.name} · Authorized by {entry.authorizer} · {entry.granted_on.isoformat()}",
            )
        )
        if not entry.active:
            withdrawal = entry.withdrawal
            events.append(
                HistoryEntry(
                    "Authorization withdrawn",
                    withdrawal.recorded_at,
                    withdrawal.recorded_name,
                    withdrawal.reason,
                    f"Withdrawn by {withdrawal.withdrawn_by} · "
                    f"{withdrawal.withdrawn_on.isoformat()}",
                )
            )
    return events


def _subject(entry, kind):
    return entry.record.area if kind == forms.ASSESSMENT else entry.record.task


def _person_can_start(user, entry):
    return training_selectors.staff(user).filter(pk=entry.record.person_id).exists()


def _detail(request, pk, kind):
    with one_reading():
        user = reading_account(request)
        assessment = kind == forms.ASSESSMENT
        history = selectors.assessment_history if assessment else selectors.authorization_history
        entries = list(history(user, pk))
        if not entries:
            raise Http404
        entry = entries[0]
        manage = may_manage(user)
        eligible = manage and _person_can_start(user, entry)
        title = _subject(entry, kind)
        if assessment:
            status = "Voided" if entry.voided else entry.get_outcome_display()
            tone = ASSESSMENT_STATUSES["Voided" if entry.voided else entry.outcome]
        else:
            status = "Active" if entry.active else "Withdrawn"
            tone = AUTHORIZATION_STATUSES[status]
        return render(
            request,
            f"training/competence/{kind}.html",
            {
                "page_title": title,
                "entry": entry,
                "status_label": status,
                "status_tone": tone,
                "manage": manage,
                "eligible": eligible,
                "ineligible": INELIGIBLE,
                "history": _assessment_history(entries)
                if assessment
                else _authorization_history(entries),
                "crumbs": [(TITLE, _url("list")), (title, None)],
            },
        )


@module_view(MODULE)
@login_required
@require_safe
def assessment(request, pk):
    return _detail(request, pk, forms.ASSESSMENT)


@module_view(MODULE)
@login_required
@require_safe
def authorization(request, pk):
    return _detail(request, pk, forms.AUTHORIZATION)


@dataclass(frozen=True)
class Action:
    kind: str
    title: str
    submit: str
    success: str
    form_class: type
    save: Callable[..., Assessment | Authorization]
    elements: bool = False
    destructive: bool = False


ACTIONS = {
    "record": Action(
        forms.ASSESSMENT,
        "Record assessment",
        "Record assessment",
        "Assessment recorded.",
        forms.RecordAssessmentForm,
        services.record_assessment,
        elements=True,
    ),
    "reassess": Action(
        forms.ASSESSMENT,
        "Record reassessment",
        "Record reassessment",
        "Reassessment recorded.",
        forms.ReassessmentForm,
        services.reassess,
        elements=True,
    ),
    "correct": Action(
        forms.ASSESSMENT,
        "Correct assessment",
        "Save correction",
        "Correction saved.",
        forms.CorrectionForm,
        services.correct_assessment,
        elements=True,
    ),
    "void": Action(
        forms.ASSESSMENT,
        "Void assessment",
        "Void assessment",
        "Assessment voided.",
        forms.VoidForm,
        services.void_assessment,
        destructive=True,
    ),
    "grant": Action(
        forms.AUTHORIZATION,
        "Grant authorization",
        "Grant authorization",
        "Authorization granted.",
        forms.FirstGrantForm,
        services.grant_authorization,
    ),
    "regrant": Action(
        forms.AUTHORIZATION,
        "Regrant authorization",
        "Regrant authorization",
        "Authorization regranted.",
        forms.RegrantForm,
        services.regrant_authorization,
    ),
    "withdraw": Action(
        forms.AUTHORIZATION,
        "Withdraw authorization",
        "Withdraw authorization",
        "Authorization withdrawn.",
        forms.WithdrawForm,
        services.withdraw_authorization,
        destructive=True,
    ),
}


def _current(user, kind, pk):
    if pk is None:
        return None
    lookup = selectors.assessments if kind == forms.ASSESSMENT else selectors.authorizations
    return get_object_or_404(lookup(user), record_id=pk)


def _initial(name, entry):
    today = laboratory_today()
    if entry is None:
        return {"assessed_on": today, "granted_on": today}, []
    values = {"expected_revision": entry.revision}
    rows = []
    if name == "correct":
        values.update({field: getattr(entry, field) for field in forms.AssessmentForm.base_fields})
        rows = [
            {field: getattr(element, field) for field in forms.ElementForm.base_fields}
            for element in entry.elements.all()
        ]
    elif name == "reassess":
        values.update(assessed_on=today, repeat_months=entry.repeat_months)
        rows = [{"name": element.name} for element in entry.elements.all()]
    elif name == "regrant":
        values["granted_on"] = today
    elif name == "withdraw":
        values["withdrawn_on"] = today
    return values, rows


def _add_element(data):
    total = min(whole_number(data.get(f"{ELEMENT_PREFIX}-TOTAL_FORMS")) or 0, MAX_ELEMENTS)
    rows = [
        {
            key: data.get(f"{ELEMENT_PREFIX}-{index}-{key}", "")
            for key in (*forms.ElementForm.base_fields, "DELETE")
        }
        for index in range(total)
    ]
    if total < MAX_ELEMENTS:
        rows.append({})
    return rows


def _entry_form(request, user, entry, name, action, *, draft=False):
    initial, rows = _initial(name, entry)
    data = request.POST if request.method == "POST" else None
    kwargs = {"user": user} if entry is None else {}
    if draft:
        rows = _add_element(data)
        initial, data = data.dict(), None
    form = action.form_class(data, initial=initial, **kwargs)
    formset = None
    if action.elements:
        formset = forms.ElementFormSet(data, initial=rows, prefix=ELEMENT_PREFIX)
        if draft:
            formset.forms[-1].fields["name"].widget.attrs["autofocus"] = True
    return form, formset


def _unavailable(user, entry, name, form):
    if entry is None:
        return ""
    token = whole_number(form["expected_revision"].value())
    if token is not None and token != entry.revision:
        return STALE
    if name in {"reassess", "regrant"} and not _person_can_start(user, entry):
        return INELIGIBLE
    if name in {"correct", "void"} and entry.voided:
        return "This assessment has already been voided."
    if name == "regrant" and entry.active:
        return "Withdraw the current authorization before granting it again."
    if name == "withdraw" and not entry.active:
        return "This authorization has already been withdrawn."
    return ""


def _form_response(request, entry, action, form, formset, blocked):
    list_url = _url("list")
    crumbs = [(TITLE, list_url)]
    cancel_url = list_url
    label = ""
    if entry is not None:
        label = _subject(entry, action.kind)
        cancel_url = _url(action.kind, entry.record_id)
        crumbs.append((label, cancel_url))
    crumbs.append((action.title, None))
    return render(
        request,
        "training/competence/assessment_form.html"
        if action.elements
        else "training/competence/action_form.html",
        {
            "page_title": action.title,
            "crumbs": crumbs,
            "entry": entry,
            "form": form,
            "subject": label,
            "subject_label": "Area" if action.kind == forms.ASSESSMENT else "Task or area",
            "formset": formset,
            "blocked": blocked,
            "cancel_url": cancel_url,
            "grouped": isinstance(form, GroupedForm),
            "submit_label": action.submit,
            "destructive": action.destructive,
            "add_element": formset is not None and formset.total_form_count() < MAX_ELEMENTS,
        },
    )


def _apply_errors(form, exc):
    if hasattr(exc, "error_dict"):
        for key, errors in exc.error_dict.items():
            form.add_error(key if key in form.fields else None, ValidationError(errors))
    else:
        form.add_error(None, exc)


@module_view(MODULE)
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def entry_form(request, name, pk=None):
    action = ACTIONS[name]
    draft = (
        action.elements and request.method == "POST" and request.POST.get("element_action") == "add"
    )
    with one_reading():
        user = reader(reading_account(request), manager=True)
        entry = _current(user, action.kind, pk)
        form, formset = _entry_form(request, user, entry, name, action, draft=draft)
        blocked = _unavailable(user, entry, name, form)
        if request.method != "POST" or draft or blocked:
            return _form_response(request, entry, action, form, formset, blocked)
        valid = form.is_valid()
        elements_valid = formset is None or formset.is_valid()
        if not valid or not elements_valid:
            return _form_response(request, entry, action, form, formset, blocked)
        data = form.cleaned_data
        if entry is not None:
            data["record_id"] = pk
        if formset is not None:
            data["elements"] = formset.record_values()
    try:
        saved = action.save(actor=user, **data)
    except ValidationError as exc:
        with one_reading():
            user = reader(reading_account(request), manager=True)
            entry = _current(user, action.kind, pk)
            form, formset = _entry_form(request, user, entry, name, action)
            blocked = _unavailable(user, entry, name, form)
            if not blocked:
                _apply_errors(form, exc)
            return _form_response(request, entry, action, form, formset, blocked)
    messages.success(request, action.success)
    return redirect(f"{NAMESPACE}:{action.kind}", pk=saved.record_id)
