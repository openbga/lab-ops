"""A private register, staff signatures and individual reviews of disclosures."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Exists, OuterRef, Value, When
from django.db.models.functions import Coalesce, Concat, NullIf, Trim
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core import signing as core_signing
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from core.lookups import staff_label
from core.modules import module_view
from documents.services import laboratory_today
from due.common import register_number
from training.personnel import selectors as personnel
from training.policies import MODULE, reader

from . import forms, selectors, services, signing
from .models import DeclarationResponse

TITLE = "Staff declarations"
LIST = "training:declarations:list"
DETAIL = "training:declarations:detail"
STALE = "This declaration changed. Check the latest record before trying again."


def _refine(rows, data):
    if status := data["status"]:
        rows = rows.filter(stopped_at__isnull=status != "stopped")
        if status != "stopped":
            rows = rows.filter(signed=status == "signed")
    if data["review"]:
        rows = rows.filter(pending=True)
    return rows


def _records(actor):
    responses = DeclarationResponse.objects.filter(assignment_id=OuterRef("pk"))
    return (
        selectors.records(actor)
        .select_related("person")
        .annotate(
            signed=Exists(responses),
            pending=Exists(responses.filter(has_interest=True, review__isnull=True)),
            eligible=Exists(personnel.active_staff().filter(pk=OuterRef("person_id"))),
        )
    )


@module_view(MODULE)
@login_required
@require_safe
def register(request):
    with one_reading():
        actor = reader(reading_account(request))
        return list_response(
            request,
            queryset=_records(actor).alias(
                reference=register_number("DEC-", "pk"),
                full_name=Coalesce(
                    NullIf(
                        Trim(Concat("person__first_name", Value(" "), "person__last_name")),
                        Value(""),
                    ),
                    "person__username",
                ),
                unscheduled=Case(
                    When(eligible=True, stopped_at__isnull=True, then=Value(False)),
                    default=Value(True),
                ),
            ),
            columns={
                "number": "pk",
                "title": "title",
                "person": "full_name",
                "due": ("unscheduled", "next_due_on"),
            },
            default_sort="due",
            form_class=forms.DeclarationFilter,
            search_fields=("reference", "title", "full_name", "person__username"),
            filter_fields={},
            refine=_refine,
            inline=("status", "review"),
            placeholder="Number, title, name or username",
            template="training/declarations/list.html",
            title=TITLE,
            extra={"can_assign": selectors.can_assign(actor), "today": laboratory_today()},
        )


@module_view(MODULE)
@login_required
@require_safe
def detail(request, pk):
    with one_reading():
        actor = reading_account(request)
        assignment = get_object_or_404(
            _records(actor).select_related("created_by", "stopped_by"), pk=pk
        )
        responses = assignment.responses.select_related("sign_off", "review__reviewed_by")
        page = Paginator(responses.order_by("-pk"), 10).get_page(request.GET.get("responses"))
        for response in page:
            response.intact = signing.intact(response)
        can_review = assignment.pending and selectors.can_review(actor, assignment)
        oldest = None
        if can_review:
            oldest = responses.filter(has_interest=True, review__isnull=True).first()
            if oldest:
                oldest.intact = signing.intact(oldest)
        return render(
            request,
            "training/declarations/detail.html",
            {
                "page_title": assignment.title,
                "crumbs": [(TITLE, reverse(LIST)), (assignment.number, None)],
                "assignment": assignment,
                "staff_member": staff_label(assignment.person),
                "today": laboratory_today(),
                "responses": page,
                "can_sign": assignment.person_id == actor.pk and not assignment.stopped_at,
                "can_stop": not assignment.stopped_at
                and personnel.can_manage(actor, assignment.person),
                "oldest": oldest,
            },
        )


def _form_page(request, title, form, *, assignment=None, **context):
    crumbs = [(TITLE, reverse(LIST))]
    if assignment:
        crumbs.append((assignment.number, reverse(DETAIL, args=[assignment.pk])))
        context["staff_member"] = staff_label(assignment.person)
    return render(
        request,
        "training/declarations/form.html",
        {
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": crumbs[-1][1],
            "form": form,
            "assignment": assignment,
            **context,
        },
    )


def _errors(form, error):
    if hasattr(error, "error_dict"):
        for key, errors in error.error_dict.items():
            form.add_error(key if key in form.fields else None, ValidationError(errors))
    else:
        form.add_error(None, error)


def _assignment_form(request):
    actor = reading_account(request)
    if not selectors.can_assign(actor):
        raise PermissionDenied
    return forms.AssignForm(request.POST if request.method == "POST" else None, actor=actor)


@module_view(MODULE)
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def assign(request):
    title = "Assign declaration"
    with one_reading():
        form = _assignment_form(request)
        if not form.is_valid():
            return _form_page(request, title, form)
    try:
        assignments = services.assign(actor=request.user, **form.cleaned_data)
    except ValidationError as error:
        with one_reading():
            form = _assignment_form(request)
            _errors(form, error)
            return _form_page(request, title, form)
    if len(assignments) == 1:
        messages.success(request, "Declaration assigned.")
        return redirect(DETAIL, pk=assignments[0].pk)
    messages.success(request, f"Declaration assigned to {len(assignments)} staff members.")
    return redirect(LIST)


def _management_form(request, pk, response_id):
    actor = reading_account(request)
    assignment = get_object_or_404(
        selectors.records(actor, manage=True).select_related("person"), pk=pk
    )
    data = request.POST if request.method == "POST" else None
    initial = {"expected_revision": assignment.revision}
    blocked = ""
    response = None
    if response_id is None:
        form = forms.StopForm(data, initial=initial)
        if assignment.stopped_at:
            blocked = "This assignment has already stopped."
    else:
        if not selectors.can_review(actor, assignment):
            raise PermissionDenied
        response = get_object_or_404(
            assignment.responses.select_related("sign_off", "review"),
            pk=response_id,
            has_interest=True,
        )
        form = forms.ReviewForm(data, initial=initial)
        if hasattr(response, "review"):
            blocked = "This interest has already been reviewed."
        elif not signing.intact(response):
            blocked = "The response does not match what was signed."
    if data is not None and whole_number(data.get("expected_revision")) != assignment.revision:
        blocked = STALE
    return {
        "assignment": assignment,
        "response": response,
        "form": form,
        "blocked": blocked,
        "destructive": response_id is None,
    }


@module_view(MODULE)
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def manage(request, pk, response_id=None):
    title = "Stop assignment" if response_id is None else "Review interest"
    with one_reading():
        context = _management_form(request, pk, response_id)
        form = context["form"]
        if context["blocked"] or not form.is_valid():
            return _form_page(request, title, **context)
    assignment = context["assignment"]
    try:
        if response_id is None:
            services.stop(actor=request.user, assignment=assignment, **form.cleaned_data)
            messages.success(request, "Assignment stopped.")
        else:
            services.review(
                actor=request.user,
                assignment=assignment,
                response=context["response"],
                **form.cleaned_data,
            )
            messages.success(request, "Interest reviewed.")
    except ValidationError as error:
        with one_reading():
            context = _management_form(request, pk, response_id)
            if not context["blocked"]:
                _errors(context["form"], error)
            return _form_page(request, title, **context)
    return redirect(DETAIL, pk=pk)


def _signature_form(request, pk):
    actor = reading_account(request)
    assignment = get_object_or_404(
        selectors.records(actor).select_related("person"), pk=pk, person_id=actor.pk
    )
    preview = signing.preview(assignment, actor)
    initial = {
        "expected_revision": assignment.revision,
        "shown_digest": preview["digest"] if preview else "",
    }
    data = request.POST if request.method == "POST" else None
    if not preview and data is not None:
        # A stopped assignment can show the unsaved answers without requesting credentials.
        initial.update({key: data.get(key) for key in ("has_interest", "disclosure", "reason")})
        data = None
    form = forms.SignForm(data, request=request, initial=initial, preview=preview)
    if preview:
        form.bind_history(signing.KIND, pk)
        if data is not None and any(data.get(key) != str(value) for key, value in initial.items()):
            form.add_error(None, "The signing details changed. Read the declaration again.")
            form.data = form.data.copy()
            for key, value in initial.items():
                form.data[key] = str(value)
    return {
        "assignment": assignment,
        "form": form,
        "preview": preview,
        "blocked": "" if preview else "This assignment has stopped. You can no longer sign it.",
    }


@transaction.non_atomic_requests
@module_view(MODULE)
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def sign(request, pk):
    # Finish reading the preview before checking fresh factors and locking for the signature.
    title = "Sign declaration"
    try:
        with one_reading():
            context = _signature_form(request, pk)
            form = context["form"]
            if request.method != "POST":
                return _form_page(request, title, **context)
            if context["blocked"] or not form.is_valid():
                page = _form_page(request, title, **context)
                form.refused()
                return page
    except PermissionDenied, Http404:
        if request.method == "POST":
            core_signing.refused(request, signing.KIND)
        raise

    if form.check_signing():
        data = form.cleaned_data
        try:
            signing.sign(
                actor=request.user,
                assignment=context["assignment"],
                expected_revision=data["expected_revision"],
                shown_digest=data["shown_digest"],
                proof=form.proof,
                has_interest=data["has_interest"],
                disclosure=data["disclosure"],
                reason=data.get("reason", ""),
                request_ref=getattr(request, "request_id", "") or "",
            )
        except ValidationError as error:
            _errors(form, error)
        else:
            messages.success(request, "Declaration signed.")
            return redirect(DETAIL, pk=pk)

    # The policy, declaration or permission to read it may have changed during the attempt.
    with one_reading():
        context = _signature_form(request, pk)
        if not context["blocked"]:
            _errors(context["form"], ValidationError(form.errors.as_data()))
        return _form_page(request, title, **context)
