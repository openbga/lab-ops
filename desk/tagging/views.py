"""Manage the laboratory's vocabulary and change one visible ticket's tags."""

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
from .forms import EditTagForm, NewTagForm, TagFilter, TicketTagsForm
from .models import TicketTag

TITLE = "Ticket tags"
EVENTS = {
    "desk.ticket_tag_created": "Ticket tag created",
    "desk.ticket_tag_changed": "Ticket tag edited",
    "desk.ticket_tag_retired": "Ticket tag retired",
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
def tag_list(request):
    with one_reading():
        _require_admin(request)
        return list_response(
            request,
            queryset=TicketTag.objects.alias(retired=Q(retired_at__isnull=False)),
            columns={"name": "name", "status": "retired", "updated_at": "updated_at"},
            default_sort="name",
            form_class=TagFilter,
            search_fields=("name",),
            filter_fields={},
            refine=_filter_status,
            inline=("status",),
            placeholder="Find by name",
            template="desk/tagging/list.html",
            title=TITLE,
        )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_safe
def tag_detail(request, pk):
    with one_reading():
        _require_admin(request)
        tag = get_object_or_404(TicketTag, pk=pk)
        history = (
            AuditEvent.objects.filter(
                object_type=TicketTag._meta.label_lower, object_id=str(pk), action__in=EVENTS
            )
            .select_related("actor")
            .order_by("occurred_at", "pk")
        )
        for event in history:
            event.title = EVENTS[event.action]
            if event.action == "desk.ticket_tag_changed":
                event.changes = [("Name", event.before["name"], event.after["name"])]
        return render(
            request,
            "desk/tagging/detail.html",
            {"page_title": tag.name, "tag": tag, "history": history},
        )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def tag_form(request, pk=None, retire=False):
    template = "desk/tagging/form.html"
    with one_reading():
        _require_admin(request)
        destination = reverse("ticket_tags:list")
        crumbs = [(TITLE, destination)]
        initial = {}
        tag = None
        if pk is None:
            title, submit, form_class = "New ticket tag", "Create tag", NewTagForm
        else:
            tag = get_object_or_404(TicketTag, pk=pk)
            if tag.retired_at and request.method != "POST":
                raise Http404
            destination = reverse("ticket_tags:detail", args=[pk])
            crumbs.append((tag.name, destination))
            initial = {"name": tag.name, "expected_revision": tag.revision}
            if retire:
                title = submit = "Retire ticket tag"
                form_class = ReasonForm
            else:
                title, submit, form_class = "Edit ticket tag", "Save changes", EditTagForm
        form = form_class(request.POST if request.method == "POST" else None, initial=initial)
        context = {
            "form": form,
            "tag": tag,
            "retire": retire,
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": destination,
            "submit_label": submit,
        }
        if not form.is_valid():
            return render(request, template, context)

    try:
        if tag is None:
            saved = services.create(actor=request.user, **form.cleaned_data)
            message = "Ticket tag created."
        else:
            change = services.retire if retire else services.update
            saved = change(actor=request.user, tag_id=pk, **form.cleaned_data)
            message = "Ticket tag retired." if retire else "Ticket tag saved."
    except TicketTag.DoesNotExist:
        raise Http404 from None
    except ValidationError as error:
        desk._errors(form, error)
        with one_reading():
            _require_admin(request)
            return render(request, template, context)
    messages.success(request, message)
    return redirect("ticket_tags:detail", pk=saved.pk)


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def ticket_tags(request, pk):
    def visible_ticket():
        actor = reading_account(request)
        if not human_accounts(User.objects.filter(pk=actor.pk)).exists():
            raise PermissionDenied
        return desk._request_or_404(actor, pk)

    def apply(data):
        services.set_tags(actor=request.user, ticket_id=pk, **data)
        return "Tags saved."

    def show(ticket, form):
        return desk._action_form(
            request,
            ticket,
            form,
            title="Edit tags",
            submit_label="Save changes",
            apply=apply,
            reread=visible_ticket,
            template="desk/tagging/ticket.html",
        )

    with one_reading():
        ticket = visible_ticket()
        if ticket.status == Status.CLOSED and not desk._posted_earlier(request, ticket):
            raise PermissionDenied("A closed ticket cannot change.")
        form = TicketTagsForm(
            request.POST if request.method == "POST" else None,
            ticket=ticket,
            expected_revision=ticket_revision(request, ticket),
        )
        if not form.is_valid():
            return show(ticket, form)
    return show(ticket, form)
