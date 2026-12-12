"""Manage problem reasons and record one on an authorized staff ticket."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from accounts.directory import human_accounts, is_unrestricted_admin
from accounts.models import User
from core.concurrency import one_reading, reading_account
from core.lists import list_response
from core.models import AuditEvent
from desk import views as desk
from desk.forms import ReasonForm, ticket_revision
from desk.models import Status

from . import services
from .forms import EditProblemReasonForm, NewProblemReasonForm, ReasonFilter, TicketReasonForm
from .models import CATEGORY_KEYS, ProblemReason

TITLE = "Problem reasons"
EVENTS = {
    "desk.problem_reason_created": "Problem reason created",
    "desk.problem_reason_changed": "Problem reason edited",
    "desk.problem_reason_retired": "Problem reason retired",
}


def _require_admin(request):
    if not is_unrestricted_admin(reading_account(request)):
        raise PermissionDenied


def _filter_status(queryset, cleaned):
    if cleaned["status"]:
        queryset = queryset.filter(retired_at__isnull=cleaned["status"] == "active")
    return queryset


@transaction.non_atomic_requests
@login_required
@never_cache
@require_safe
def reason_list(request):
    with one_reading():
        _require_admin(request)
        return list_response(
            request,
            queryset=ProblemReason.objects.select_related("category").alias(
                retired=Q(retired_at__isnull=False)
            ),
            columns={
                "name": "name",
                "category": "category__name",
                "status": "retired",
                "updated_at": "updated_at",
            },
            default_sort="name",
            form_class=ReasonFilter,
            search_fields=("name",),
            filter_fields={"category": "category"},
            refine=_filter_status,
            inline=("category", "status"),
            placeholder="Find by name",
            template="desk/problem_reasons/list.html",
            title=TITLE,
        )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_safe
def reason_detail(request, pk):
    with one_reading():
        _require_admin(request)
        reason = get_object_or_404(
            ProblemReason.objects.select_related("category", "updated_by"), pk=pk
        )
        history = (
            AuditEvent.objects.filter(
                object_type=ProblemReason._meta.label_lower, object_id=str(pk), action__in=EVENTS
            )
            .select_related("actor")
            .order_by("occurred_at", "pk")
        )
        for event in history:
            event.title = EVENTS[event.action]
            if event.action == "desk.problem_reason_changed":
                event.changes = [("Name", event.before["name"], event.after["name"])]
            elif event.action == "desk.problem_reason_retired":
                event.changes = [("Status", "Active", "Retired")]
        return render(
            request,
            "desk/problem_reasons/detail.html",
            {"page_title": reason.name, "problem_reason": reason, "history": history},
        )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def reason_form(request, pk=None, retire=False):
    template = "desk/problem_reasons/form.html"
    with one_reading():
        _require_admin(request)
        destination = reverse("problem_reasons:list")
        crumbs = [(TITLE, destination)]
        initial = {}
        existing = None
        if pk is None:
            title, submit = "New problem reason", "Create problem reason"
            form_class = NewProblemReasonForm
        else:
            existing = get_object_or_404(ProblemReason.objects.select_related("category"), pk=pk)
            if existing.retired_at and request.method != "POST":
                raise Http404
            destination = reverse("problem_reasons:detail", args=[pk])
            crumbs.append((existing.name, destination))
            initial = {"name": existing.name, "expected_revision": existing.revision}
            if retire:
                title = submit = "Retire problem reason"
                form_class = ReasonForm
            else:
                title, submit = "Edit problem reason", "Save changes"
                form_class = EditProblemReasonForm
        form = form_class(request.POST if request.method == "POST" else None, initial=initial)
        context = {
            "form": form,
            "problem_reason": existing,
            "retire": retire,
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": destination,
            "submit_label": submit,
        }
        if not form.is_valid():
            return render(request, template, context)

    try:
        if existing is None:
            saved = services.create(actor=request.user, **form.cleaned_data)
            message = "Problem reason created."
        else:
            change = services.retire if retire else services.update
            saved = change(actor=request.user, problem_reason_id=pk, **form.cleaned_data)
            message = "Problem reason retired." if retire else "Problem reason saved."
    except ProblemReason.DoesNotExist:
        raise Http404 from None
    except ValidationError as error:
        desk._errors(form, error)
        with one_reading():
            _require_admin(request)
            return render(request, template, context)
    messages.success(request, message)
    return redirect("problem_reasons:detail", pk=saved.pk)


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def ticket_reason(request, pk):
    def visible_ticket():
        actor = reading_account(request)
        if not human_accounts(User.objects.filter(pk=actor.pk)).exists():
            raise PermissionDenied
        return desk._request_or_404(actor, pk)

    def apply(data):
        services.set_problem_reason(actor=request.user, ticket_id=pk, **data)
        return "Problem reason saved."

    def show(ticket, form):
        return desk._action_form(
            request,
            ticket,
            form,
            title="Change problem reason",
            submit_label="Save changes",
            apply=apply,
            reread=visible_ticket,
            template="desk/problem_reasons/ticket.html",
        )

    with one_reading():
        ticket = visible_ticket()
        if not desk._posted_earlier(request, ticket):
            if ticket.status == Status.CLOSED:
                raise PermissionDenied("A closed ticket cannot change.")
            if ticket.category.key not in CATEGORY_KEYS:
                raise PermissionDenied("This ticket's category does not use problem reasons.")
        form = TicketReasonForm(
            request.POST if request.method == "POST" else None,
            ticket=ticket,
            expected_revision=ticket_revision(request, ticket),
        )
        if not form.is_valid():
            return show(ticket, form)
    return show(ticket, form)
