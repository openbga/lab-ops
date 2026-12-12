"""Staff register of proficiency events and the assigned participants' sign-off pages."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Case, Q, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from accounts import kept
from core import history
from core.concurrency import one_reading, reading_account
from core.lists import list_response
from locations.quality import filter_laboratory

from . import proficiency, proficiency_signing, selectors
from .proficiency_forms import (
    AnalystForm,
    CorrectEventForm,
    DirectorForm,
    EvaluationForm,
    EventForm,
    ProficiencyFilter,
)
from .views import Closing, _closing_response, _drawn_in_reading, _errors, _form_response

LIST_TITLE = "Proficiency testing"
MANAGE = "Only supervisors can register, correct or evaluate proficiency events."
COLUMNS = {
    "number": "pk",
    "program": "program",
    "reference": "reference",
    "laboratory": "laboratory__name",
    "due_on": ("evaluated", "due_on"),
    "analyst": "analyst__username",
    "director": "director__username",
}


def _event_url(event):
    return reverse("nonconformance:proficiency-detail", args=[event.pk])


def _crumbs(title, event=None):
    crumbs = [(LIST_TITLE, reverse("nonconformance:proficiency-list"))]
    if event:
        crumbs.append((event.number, _event_url(event)))
    return [*crumbs, (title, None)]


def _event(user, pk):
    events = proficiency.staff_events(user).select_related(
        "laboratory",
        "analyst",
        "director",
        "analyst_sign_off",
        "director_sign_off",
        "nonconformance",
        "created_by",
        "evaluated_by",
    )
    return get_object_or_404(events, pk=pk)


def _manager(user):
    if not proficiency.can_manage(user):
        raise PermissionDenied(MANAGE)


def proficiency_list_query(user):
    def refine(rows, data):
        if data["assignment"] == "mine":
            rows = rows.filter(Q(analyst=user) | Q(director=user))
        if data["status"]:
            rows = proficiency.filter_state(rows, data["status"])
        return filter_laboratory(rows, data["laboratory"])

    rows = proficiency.staff_events(user).select_related("laboratory", "analyst", "director")
    return {
        "queryset": rows.annotate(evaluated=Case(When(acceptable=None, then=0), default=1)),
        "form_class": ProficiencyFilter,
        "search_fields": ("program", "reference"),
        "filter_fields": {},
        "refine": refine,
    }


@login_required
@require_GET
def proficiency_list(request):
    with one_reading():
        user = reading_account(request)
        return list_response(
            request,
            **proficiency_list_query(user),
            columns=COLUMNS,
            default_sort="due_on",
            template="nonconformance/proficiency_list.html",
            title=LIST_TITLE,
            inline=("status", "assignment"),
            more=("laboratory",),
            placeholder="Program or external reference",
            extra={
                "today": selectors.laboratory_today(),
                "create_url": reverse("nonconformance:proficiency-create")
                if proficiency.can_manage(user)
                else "",
            },
        )


@login_required
@require_GET
def proficiency_detail(request, pk):
    with one_reading():
        user = reading_account(request)
        event = _event(user, pk)
        analyst_ok = proficiency_signing.analyst_intact(event)
        both_ok = proficiency_signing.signatures_intact(event)
        return render(
            request,
            "nonconformance/proficiency_detail.html",
            {
                "page_title": event.number,
                "event": event,
                "today": selectors.laboratory_today(),
                "manager": proficiency.can_manage(user),
                "assignments_unavailable": not event.director_sign_off_id
                and not proficiency_signing.assignments_eligible(event),
                "sign_analyst": proficiency_signing.can_sign_analyst(user, event),
                "sign_director": proficiency_signing.can_sign_director(user, event),
                "analyst_ok": analyst_ok,
                "both_ok": both_ok,
                "history": history.read_history(user, "proficiency", pk),
                "toc": [
                    ("details-heading", "Event details"),
                    ("signatures-heading", "Sign-offs"),
                    ("evaluation-heading", "Evaluation"),
                    ("history-heading", "History"),
                ],
            },
        )


@login_required
@_drawn_in_reading
def proficiency_create(request):
    user = request.user
    proficiency.staff_events(user)
    _manager(user)
    title = "New proficiency event"
    form = EventForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            event = proficiency.create_event(actor=user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Proficiency event created.")
            return redirect(_event_url(event))
    return render(
        request,
        "nonconformance/proficiency_form.html",
        {
            "page_title": title,
            "submit_label": "Create proficiency event",
            "form": form,
            "kept": kept.prepare(request, form, "proficiency-new"),
            "cancel_url": reverse("nonconformance:proficiency-list"),
            "crumbs": _crumbs(title),
        },
    )


def _change(request, event, form, *, title, save, success, unavailable, action):
    url = _event_url(event)

    def apply(data):
        save(actor=request.user, event=event, **data)

    return _form_response(
        request,
        event,
        form,
        title=title,
        submit_label=title,
        apply=apply,
        success=success,
        unavailable=unavailable,
        template="nonconformance/proficiency_form.html",
        extra={"event": event, "cancel_url": url, "crumbs": _crumbs(title, event)},
        keep=f"proficiency-{event.pk}-{action}",
        url=url,
        stale=proficiency.STALE,
    )


@login_required
@_drawn_in_reading
def proficiency_edit(request, pk):
    event = _event(request.user, pk)
    _manager(request.user)
    form = CorrectEventForm(
        request.POST if request.method == "POST" else None,
        event=event,
        initial={
            "expected_revision": event.revision,
            "program": event.program,
            "reference": event.reference,
            "due_on": event.due_on,
            "laboratory": event.laboratory_id,
            "analyst": event.analyst_id,
            "director": event.director_id,
        },
    )
    return _change(
        request,
        event,
        form,
        title="Correct event",
        save=proficiency.update_event,
        success="Event corrected.",
        unavailable=proficiency.EVALUATED if event.acceptable is not None else "",
        action="edit",
    )


@login_required
@_drawn_in_reading
def proficiency_evaluate(request, pk):
    event = _event(request.user, pk)
    _manager(request.user)
    correcting = event.acceptable is not None
    form = EvaluationForm(
        request.POST if request.method == "POST" else None,
        event=event,
        initial={
            "expected_revision": event.revision,
            "score": event.score,
            "acceptable": str(event.acceptable).lower() if correcting else "",
            "evaluation": event.evaluation,
        },
    )
    return _change(
        request,
        event,
        form,
        title="Correct evaluation" if correcting else "Record evaluation",
        save=proficiency.evaluate,
        success="Evaluation corrected." if correcting else "Evaluation recorded.",
        unavailable="" if proficiency_signing.signatures_intact(event) else proficiency.UNSIGNED,
        action="evaluate",
    )


def _sign(request, pk, *, director):
    """Use the Quality signing form, including its pre-credential checks and fresh preview."""
    role = "director" if director else "analyst"
    title = f"Sign as {role}"
    form_class = DirectorForm if director else AnalystForm
    sign = proficiency_signing.sign_director if director else proficiency_signing.sign_analyst

    def read():
        with one_reading():
            user = reading_account(request)
            event = _event(user, pk)
            assigned = (
                user.pk == event.director_id and proficiency.can_manage(user)
                if director
                else user.pk == event.analyst_id
            )
            preview = proficiency_signing.preview(event, user) if assigned else None
            return Closing(
                record=event,
                facts=preview["facts"] if preview else {},
                signer=user,
                allowed=assigned,
                unavailable="" if preview else f"This event is not awaiting your {role} sign-off.",
                url=_event_url(event),
            )

    def submit(event, data, proof, request_ref):
        sign(
            actor=request.user,
            event=event,
            expected_revision=data["expected_revision"],
            shown_digest=data["shown_digest"],
            proof=proof,
            request_ref=request_ref,
        )

    return _closing_response(
        request,
        read,
        form_class=form_class,
        close=submit,
        stale=proficiency.STALE,
        refusal=f"Only the assigned {role} can sign this event as {role}.",
        success=f"{role.capitalize()} signed.",
        keep="",
        template="nonconformance/proficiency_sign.html",
        context=lambda state: {
            "page_title": title,
            "submit_label": title,
            "meaning": proficiency_signing.MEANING[form_class.signing_kind].label,
            "crumbs": _crumbs(title, state.record),
        },
    )


@login_required
@_drawn_in_reading
def proficiency_analyst(request, pk):
    return _sign(request, pk, director=False)


@login_required
@_drawn_in_reading
def proficiency_director(request, pk):
    return _sign(request, pk, director=True)
