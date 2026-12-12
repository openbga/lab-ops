"""Training records for supervisors and a private combined history for each staff member."""

from dataclasses import dataclass
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Value
from django.db.models.functions import Coalesce, Concat, NullIf, Trim
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.grids import GridRequest, active_filters, shown
from core.ids import whole_number
from core.lists import list_response, toolbar_context
from core.modules import module_view

from . import selectors, services
from .forms import (
    AttendanceFormSet,
    CorrectionForm,
    HistoryFilter,
    ReviewForm,
    TrainingFilter,
    TrainingForm,
)
from .models import MAX_ATTENDEES
from .personnel.views import person_context
from .policies import MODULE, may_manage

TITLE = "Training"
PEOPLE_TITLE = "People"
CREATE_TITLE = "New training record"
CORRECT_TITLE = "Correct training record"
REVIEW_TITLE = "Review training record"
ATTENDANCE_PREFIX = "attendance"
STALE = (
    "This record changed after you opened it. Your entries were kept. "
    "Open the current record to compare before trying again."
)
DOCUMENTS_OFF = (
    "This training is linked to a controlled document. "
    "Turn on Controlled documents to correct or review it."
)
SELF_REVIEW = "A supervisor who attended this training cannot review it."
ALREADY_REVIEWED = "This revision has already been reviewed."


def _refine_records(queryset, data):
    if data["review"]:
        return queryset.filter(review__isnull=data["review"] == "pending")
    return queryset


@module_view(MODULE)
@login_required
@require_safe
def training_list(request):
    with one_reading():
        user = reading_account(request)
        if not may_manage(user):
            request.documentation_page = ("training:person", {})
            return _person_page(request, user, user.pk, TITLE)
        return list_response(
            request,
            queryset=selectors.records(user).alias(
                display_topic=Coalesce(NullIf("topic", Value("")), "document_label"),
            ),
            columns={
                "completed": "completed_on",
                "topic": "display_topic",
                "trainer": "trainer",
                "kind": "kind",
            },
            default_sort="-completed",
            form_class=TrainingFilter,
            search_fields=("topic", "document_label", "trainer"),
            filter_fields={"kind": "kind"},
            refine=_refine_records,
            inline=("kind", "review"),
            placeholder="Topic, document or trainer",
            template="training/training_list.html",
            title=TITLE,
        )


@module_view(MODULE)
@login_required
@require_safe
def people(request):
    with one_reading():
        user = reading_account(request)
        if not may_manage(user):
            raise PermissionDenied("Only supervisors can see other people's training history.")
        return list_response(
            request,
            queryset=selectors.people(user).alias(
                full_name=Trim(Concat("first_name", Value(" "), "last_name")),
                sort_name=Coalesce(NullIf("last_name", Value("")), "username"),
            ),
            columns={"name": "sort_name", "username": "username"},
            default_sort="name",
            form_class=SearchFilter,
            search_fields=("full_name", "username"),
            filter_fields={},
            placeholder="Name or username",
            template="training/people.html",
            title=PEOPLE_TITLE,
            extra={"crumbs": [(TITLE, reverse("training:list")), (PEOPLE_TITLE, None)]},
        )


def _person_name(person):
    return person.get_full_name() or person.get_username()


def _person_page(request, user, person_id, title=None):
    if person_id != user.pk and not may_manage(user):
        raise PermissionDenied("You can only see your own training history.")
    person = get_object_or_404(selectors.people(user), pk=person_id)
    items = selectors.person_history(user, person.pk)
    columns = {"date": "day", "title": "title"}
    try:
        grid = GridRequest.parse(request.GET, columns, "-date")
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    filter_form = HistoryFilter({**request.GET.dict(), "q": grid.query})
    if filter_form.is_valid():
        query = filter_form.cleaned_data["q"].casefold()
        kind = filter_form.cleaned_data["kind"]
        items = [
            item
            for item in items
            if (not kind or item.kind == kind) and query in item.title.casefold()
        ]
        if grid.sort != "-date":
            items.sort(
                key=(lambda item: item.day)
                if grid.sort == "date"
                else (lambda item: item.title.casefold()),
                reverse=grid.sort.startswith("-"),
            )
        shown(request, grid)
    else:
        items = []
    chips = active_filters(request, filter_form)
    name = _person_name(person)
    title = title or f"Training history for {name}"
    crumbs = []
    if request.resolver_match.url_name == "person":
        crumbs = [(TITLE, reverse("training:list"))]
        if may_manage(user):
            crumbs.append((PEOPLE_TITLE, reverse("training:people")))
        crumbs.append((name, None))
    return render(
        request,
        "training/person.html",
        {
            "page_title": title,
            "person": person,
            **person_context(request, user, person),
            "crumbs": crumbs,
            "page_obj": Paginator(items, grid.per_page).get_page(grid.page_number),
            "filter_form": filter_form,
            "q": grid.query,
            "sort": grid.sort,
            "per_page": grid.per_page,
            "active_filters": chips,
            **toolbar_context(
                filter_form, chips, inline=("kind",), placeholder="Topic or document"
            ),
        },
    )


@module_view(MODULE)
@login_required
@require_safe
def person(request, person_id):
    with one_reading():
        user = reading_account(request)
        return _person_page(request, user, person_id)


def _topic(record):
    return record.topic or record.document_label


def _number(record):
    return f"Training record {record.record_id}"


def _record(user, pk):
    return get_object_or_404(selectors.records(user), record_id=pk)


def _review_unavailable(record, user):
    if hasattr(record, "review"):
        return ALREADY_REVIEWED
    if any(attendee.person_id == user.pk for attendee in record.attendees.all()):
        return SELF_REVIEW
    return ""


def _documents_unavailable(record):
    return bool(record and record.version_id and not record.document_id)


@dataclass(frozen=True)
class HistoryEntry:
    title: str
    at: datetime
    attribution: str
    reason: str = ""
    changes: tuple = ()


def _roster(revision):
    entries = []
    for attendee in revision.attendees.all():
        details = f"account {attendee.person_id}"
        if attendee.job_title:
            details = f"{attendee.job_title}, {details}"
        entries.append(f"{attendee.name} ({details})")
    return ", ".join(entries)


def _snapshot(revision):
    return {
        "Type": revision.get_kind_display(),
        "Topic": revision.topic,
        "Document version": revision.document_label,
        "Completed on": revision.completed_on.isoformat(),
        "Method": revision.method,
        "Trainer": revision.trainer,
        "Summary": revision.summary,
        "Attendees": _roster(revision),
        "Expires on": revision.expires_on.isoformat() if revision.expires_on else None,
        "Repeat interval (months)": revision.repeat_months,
        "Trainer qualifications": revision.trainer_qualifications,
        "Materials": revision.materials,
        "Trainer address": revision.trainer_address,
        "Training and testing statement": revision.certification,
    }


def _history(revisions):
    history = []
    before = {}
    for revision in reversed(list(revisions)):
        after = _snapshot(revision)
        action = "corrected" if before else "recorded"
        changes = tuple(
            (label, value, after[label]) for label, value in before.items() if value != after[label]
        )
        history.append(
            HistoryEntry(
                f"Revision {revision.number} {action}",
                revision.recorded_at,
                f"Recorded by {revision.recorded_name}",
                revision.reason,
                changes,
            )
        )
        if hasattr(revision, "review"):
            review = revision.review
            history.append(
                HistoryEntry(
                    f"Revision {revision.number} reviewed",
                    review.reviewed_at,
                    f"Reviewed by {review.reviewer_name}",
                    review.note,
                )
            )
        before = after
    return sorted(history, key=lambda entry: entry.at)


@module_view(MODULE)
@login_required
@require_safe
def detail(request, pk):
    with one_reading():
        user = reading_account(request)
        record = _record(user, pk)
        documents_unavailable = _documents_unavailable(record)
        return render(
            request,
            "training/detail.html",
            {
                "page_title": _topic(record),
                "record": record,
                "number": _number(record),
                "history": _history(selectors.revisions(user, pk)),
                "documents_unavailable": DOCUMENTS_OFF if documents_unavailable else "",
                "review_unavailable": _review_unavailable(record, user),
                "crumbs": [(TITLE, reverse("training:list")), (_number(record), None)],
            },
        )


def _initial(record):
    if not record:
        return {}, []
    data = {name: getattr(record, name) for name in TrainingForm.base_fields if name != "version"}
    data.update(version=record.version_id, expected_revision=record.revision)
    rows = [
        {"person": item.person_id, "job_title": item.job_title} for item in record.attendees.all()
    ]
    return data, rows


def _with_extra_row(data):
    """Use posted values as the next form's initial values without attempting a save."""
    count = whole_number(data.get(f"{ATTENDANCE_PREFIX}-TOTAL_FORMS"))
    count = min(count or 0, MAX_ATTENDEES)
    rows = [
        {
            name: data.get(f"{ATTENDANCE_PREFIX}-{index}-{name}", "")
            for name in ("person", "job_title")
        }
        for index in range(count)
    ]
    if len(rows) < MAX_ATTENDEES:
        rows.append({})
    return rows


def _entry_form(request, user, record, *, draft=False):
    initial, rows = _initial(record)
    data = request.POST if request.method == "POST" else None
    if draft:
        rows = _with_extra_row(data)
        initial = data.dict()
        data = None
    form = (CorrectionForm if record else TrainingForm)(data, user=user, initial=initial)
    frozen = {item.person_id: item.name for item in record.attendees.all()} if record else {}
    formset = AttendanceFormSet(
        data,
        initial=rows,
        prefix=ATTENDANCE_PREFIX,
        kind=form["kind"].value(),
        form_kwargs={"people": selectors.staff(user, revision=record), "frozen_names": frozen},
    )
    if draft and formset.forms:
        formset.forms[-1].fields["person"].widget.attrs["autofocus"] = True
    return form, formset


def _errors(form, exc):
    if not hasattr(exc, "error_dict"):
        form.add_error(None, exc)
        return
    for key, errors in exc.error_dict.items():
        form.add_error(key if key in form.fields else None, ValidationError(errors))


def _blocked(record, user, form, *, reviewing=False):
    if reviewing and _review_unavailable(record, user) == SELF_REVIEW:
        raise PermissionDenied(SELF_REVIEW)
    if _documents_unavailable(record):
        return DOCUMENTS_OFF
    if reviewing and _review_unavailable(record, user):
        return ALREADY_REVIEWED
    if record and form["expected_revision"].value() is not None:
        token = whole_number(form["expected_revision"].value())
        if token is not None and token != record.revision:
            return STALE
    return ""


def _form_response(request, title, form, record=None, formset=None, blocked=""):
    list_url = reverse("training:list")
    cancel_url = reverse("training:detail", args=[record.record_id]) if record else list_url
    crumbs = [(TITLE, list_url)]
    if record:
        crumbs.append((_number(record), cancel_url))
    crumbs.append((title, None))
    return render(
        request,
        "training/entry_form.html" if formset is not None else "training/review_form.html",
        {
            "page_title": title,
            "crumbs": crumbs,
            "record": record,
            "number": _number(record) if record else "",
            "form": form,
            "formset": formset,
            "add_attendee": formset is not None and formset.total_form_count() < MAX_ATTENDEES,
            "cancel_url": cancel_url,
            "submit_label": {
                CREATE_TITLE: "Record training",
                CORRECT_TITLE: "Save correction",
                REVIEW_TITLE: "Record review",
            }[title],
            "blocked": blocked,
        },
    )


def _entry(request, pk=None):
    title = CORRECT_TITLE if pk is not None else CREATE_TITLE
    draft = request.method == "POST" and request.POST.get("attendee_action") == "add"
    with one_reading():
        user = reading_account(request)
        record = _record(user, pk) if pk is not None else None
        form, formset = _entry_form(request, user, record, draft=draft)
        blocked = _blocked(record, user, form)
        if request.method != "POST" or draft or blocked:
            return _form_response(request, title, form, record, formset, blocked)
        fields_valid = form.is_valid()
        roster_valid = formset.is_valid()
        if not fields_valid or not roster_valid:
            return _form_response(request, title, form, record, formset)
        data = {**form.cleaned_data, **formset.record_values()}

    try:
        if record is None:
            saved = services.create_record(actor=user, **data)
        else:
            saved = services.correct_record(actor=user, record_id=pk, **data)
    except ValidationError as exc:
        with one_reading():
            user = reading_account(request)
            record = _record(user, pk) if pk is not None else None
            form, formset = _entry_form(request, user, record)
            blocked = _blocked(record, user, form)
            if not blocked:
                _errors(form, exc)
            return _form_response(request, title, form, record, formset, blocked)
    messages.success(request, "Correction saved." if record else "Training recorded.")
    return redirect("training:detail", pk=saved.record_id)


@module_view(MODULE)
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def create(request):
    return _entry(request)


@module_view(MODULE)
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def correct(request, pk):
    return _entry(request, pk)


def _review_form(request, record):
    return ReviewForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_revision": record.revision},
    )


@module_view(MODULE)
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def review(request, pk):
    with one_reading():
        user = reading_account(request)
        record = _record(user, pk)
        form = _review_form(request, record)
        blocked = _blocked(record, user, form, reviewing=True)
        if blocked or request.method != "POST" or not form.is_valid():
            return _form_response(request, REVIEW_TITLE, form, record, blocked=blocked)
    try:
        services.review_record(actor=user, record_id=pk, **form.cleaned_data)
    except ValidationError as exc:
        with one_reading():
            user = reading_account(request)
            record = _record(user, pk)
            form = _review_form(request, record)
            blocked = _blocked(record, user, form, reviewing=True)
            if not blocked:
                _errors(form, exc)
            return _form_response(request, REVIEW_TITLE, form, record, blocked=blocked)
    messages.success(request, "Review recorded.")
    return redirect("training:detail", pk=pk)
