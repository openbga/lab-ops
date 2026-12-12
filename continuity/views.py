"""Internal service disruptions and continuity plan exercises."""

from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.forms.models import model_to_dict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from client_notices.views import STATE_TONES as NOTICE_TONES
from core.forms import SearchFilter
from core.history import read_subject_history
from core.ids import whole_number
from core.lists import list_response
from due.common import register_number
from nonconformance.views import _drawn_in_reading, _errors

from . import forms, selectors, services

DISRUPTIONS = "Service disruptions"
EXERCISES = "Continuity exercises"
form_methods = require_http_methods(["GET", "HEAD", "POST"])


@login_required
@never_cache
@require_safe
@_drawn_in_reading
def disruption_list(request):
    actor = selectors.require_manager(request.user)
    rows = (
        selectors.disruptions(actor)
        .select_related("notice")
        .alias(
            search_number=register_number("DIS-", "pk"),
            restored=Q(ended_at__isnull=False),
        )
    )

    def refine(rows, filters):
        if state := filters["state"]:
            rows = rows.filter(restored=state == "restored")
        return rows

    return list_response(
        request,
        queryset=rows,
        columns={
            "number": "pk",
            "state": "restored",
            "kind": "kind",
            "started_at": "started_at",
            "ended_at": "ended_at",
            "notice": "notice_id",
        },
        default_sort="-started_at",
        form_class=partial(forms.DisruptionFilter, actor=actor),
        search_fields=("search_number", "title"),
        filter_fields={"kind": "kind", "notice": "notice"},
        refine=refine,
        inline=("state", "kind", "notice"),
        template="continuity/list.html",
        title=DISRUPTIONS,
        placeholder="Number or title",
    )


@login_required
@never_cache
@require_safe
@_drawn_in_reading
def exercises(request):
    actor = selectors.require_manager(request.user)
    return list_response(
        request,
        queryset=selectors.exercises(actor).alias(search_number=register_number("EXR-", "pk")),
        columns={"number": "pk", "occurred_on": "occurred_on", "scenario": "scenario"},
        default_sort="-occurred_on",
        form_class=SearchFilter,
        search_fields=("search_number", "scenario"),
        filter_fields={},
        template="continuity/exercises.html",
        title=EXERCISES,
        placeholder="Number or scenario",
    )


def _crumbs(record=None, *, exercise=False):
    crumbs = []
    if exercise:
        crumbs.append((DISRUPTIONS, None))
        crumbs.append((EXERCISES, reverse("continuity:exercises")))
    else:
        crumbs.append((DISRUPTIONS, reverse("continuity:list")))
    if record:
        route = "continuity:exercise" if exercise else "continuity:detail"
        crumbs.append((record.number, reverse(route, args=[record.pk])))
    return crumbs


@login_required
@never_cache
@require_safe
@_drawn_in_reading
def detail(request, pk):
    actor = selectors.require_manager(request.user)
    subject, history = read_subject_history(actor, "disruption", pk)
    row = subject.record
    notice_status = row.notice.status if row.notice_id else None
    return render(
        request,
        "continuity/detail.html",
        {
            "page_title": row.number,
            "crumbs": _crumbs(row),
            "disruption": row,
            "notice_status": notice_status,
            "notice_tone": NOTICE_TONES.get(notice_status),
            "history": history.entries,
        },
    )


@login_required
@never_cache
@require_safe
@_drawn_in_reading
def exercise(request, pk):
    actor = selectors.require_manager(request.user)
    subject, history = read_subject_history(actor, "continuity-exercise", pk)
    row = subject.record
    return render(
        request,
        "continuity/exercise.html",
        {
            "page_title": row.number,
            "crumbs": _crumbs(row, exercise=True),
            "exercise": row,
            "history": history.entries,
        },
    )


def _form(
    request, actor, form_class, save, *, title, success, record=None, exercise=False, notice=None
):
    initial = {}
    if record:
        initial = model_to_dict(record, fields=form_class.base_fields)
        initial["expected_revision"] = record.revision
    elif notice:
        initial["notice"] = notice.pk
    form = form_class(
        request.POST if request.method == "POST" else None,
        initial=initial,
        **({} if exercise else {"actor": actor}),
    )
    if form.is_bound and form.is_valid():
        try:
            saved = save(actor=actor, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, success)
            return redirect("continuity:exercise" if exercise else "continuity:detail", saved.pk)

    crumbs = _crumbs(record, exercise=exercise)
    with timezone.override(None):
        return render(
            request,
            "continuity/form.html",
            {
                "page_title": title,
                "crumbs": [*crumbs, (title, None)],
                "form": form,
                "record": record,
                "keep": f"continuity-{request.resolver_match.url_name}",
                "keep_id": record.pk if record else None,
                "cancel_url": reverse("client_notices:detail", args=[notice.pk])
                if notice
                else crumbs[-1][1],
                "submit_label": "Save changes" if record else title,
            },
        )


@login_required
@never_cache
@form_methods
@_drawn_in_reading
def disruption_form(request, pk=None):
    actor = selectors.require_manager(request.user)
    if pk is not None:
        row = get_object_or_404(selectors.disruptions(actor), pk=pk)
        return _form(
            request,
            actor,
            forms.EditDisruptionForm,
            partial(services.edit, disruption=row),
            record=row,
            title="Edit disruption",
            success="Disruption updated.",
        )
    notice = None
    if "notice" in request.GET:
        notice = get_object_or_404(selectors.notices(actor), pk=whole_number(request.GET["notice"]))
    return _form(
        request,
        actor,
        forms.DisruptionForm,
        services.create,
        notice=notice,
        title="Log disruption",
        success="Disruption logged.",
    )


@login_required
@never_cache
@form_methods
@_drawn_in_reading
def exercise_form(request, pk=None):
    actor = selectors.require_manager(request.user)
    if pk is not None:
        row = get_object_or_404(selectors.exercises(actor), pk=pk)
        return _form(
            request,
            actor,
            forms.CorrectExerciseForm,
            partial(services.correct_exercise, exercise=row),
            record=row,
            exercise=True,
            title="Correct exercise",
            success="Exercise corrected.",
        )
    return _form(
        request,
        actor,
        forms.ExerciseForm,
        services.record_exercise,
        exercise=True,
        title="Record exercise",
        success="Exercise recorded.",
    )
