"""Administrators maintain the words staff can choose in the ticket composer."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q, Value
from django.db.models.functions import Coalesce
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading
from core.lab_profile_views import _service_errors
from core.lists import list_response

from . import selectors, services
from .forms import ReplyTemplateFilter, ReplyTemplateForm, RetireTemplateForm
from .models import KIND_CHOICES, ReplyTemplate, render_text

LIST_TITLE = "Reply templates"
CREATE_TITLE = "New reply template"
EDIT_TITLE = "Edit reply template"
RETIRE_TITLE = "Retire reply template"
HISTORY_TITLES = {
    "desk.reply_template_created": "Reply template created",
    "desk.reply_template_changed": "Reply template edited",
    "desk.reply_template_retired": "Reply template retired",
}


def _filter_status(entries, cleaned):
    if cleaned["status"]:
        entries = entries.filter(retired_at__isnull=cleaned["status"] == "active")
    return entries


@transaction.non_atomic_requests
@login_required
@never_cache
@require_safe
def template_list(request):
    with one_reading():
        entries = selectors.managed_templates(request.user).alias(
            is_retired=Q(retired_at__isnull=False),
            team_label=Coalesce("team__name", Value("All staff")),
        )
        return list_response(
            request,
            queryset=entries,
            columns={"name": "name", "status": "is_retired", "kind": "kind", "team": "team_label"},
            default_sort="name",
            form_class=ReplyTemplateFilter,
            search_fields=("name",),
            filter_fields={"kind": "kind"},
            refine=_filter_status,
            inline=("status", "kind"),
            placeholder="Find by name",
            template="desk/reply_templates/list.html",
            title=LIST_TITLE,
        )


@transaction.non_atomic_requests
@login_required
@never_cache
@require_safe
def template_detail(request, pk):
    with one_reading():
        entry = get_object_or_404(selectors.managed_templates(request.user), pk=pk)
        kinds = dict(KIND_CHOICES)
        history = list(
            selectors.history(request.user, entry.pk).filter(action__in=HISTORY_TITLES).reverse()
        )
        for event in history:
            event.title = HISTORY_TITLES[event.action]
            event.kind_label = kinds[event.after["kind"]]
        return render(
            request,
            "desk/reply_templates/detail.html",
            {"page_title": entry.name, "entry": entry, "history": history},
        )


def _form_context(form, *, entry, title, submit_label):
    destination = reverse("reply_templates:list")
    crumbs = [(LIST_TITLE, destination)]
    if entry:
        destination = reverse("reply_templates:detail", args=[entry.pk])
        crumbs.append((entry.name, destination))
    return {
        "page_title": title,
        "crumbs": [*crumbs, (title, None)],
        "entry": entry,
        "form": form,
        "cancel_url": destination,
        "submit_label": submit_label,
    }


def _edit_target(request, pk):
    if pk is None:
        if not selectors.can_manage(request.user):
            raise PermissionDenied
        return None
    entry = get_object_or_404(selectors.managed_templates(request.user), pk=pk)
    if entry.retired_at and request.method != "POST":
        raise Http404
    return entry


def _render_refusal(request, template, context, error):
    _service_errors(context["form"], error)
    with one_reading():
        if not selectors.can_manage(request.user):
            raise PermissionDenied
        return render(request, template, context)


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def template_form(request, pk=None):
    template = "desk/reply_templates/form.html"
    with one_reading():
        entry = _edit_target(request, pk)
        data = request.POST if request.method == "POST" else None
        form = ReplyTemplateForm(data, entry=entry)
        context = _form_context(
            form,
            entry=entry,
            title=EDIT_TITLE if entry else CREATE_TITLE,
            submit_label="Save changes" if entry else "Create template",
        )
        if data is not None and data.get("preview") == "1":
            if form.preview():
                context["preview"] = render_text(
                    form.cleaned_data["text"],
                    ticket_number="REQ-000123",
                    client_name="Example Clinic",
                    laboratory_name="Example Laboratory",
                )
                form.fields["text"].widget.attrs["autofocus"] = True
            return render(request, template, context)
        if not form.is_valid():
            return render(request, template, context)

    try:
        if entry is None:
            saved = services.create(actor=request.user, **form.cleaned_data)
        else:
            saved = services.update(actor=request.user, template_id=pk, **form.cleaned_data)
    except ReplyTemplate.DoesNotExist:
        raise Http404 from None
    except ValidationError as exc:
        return _render_refusal(request, template, context, exc)
    messages.success(
        request, "Reply template created." if entry is None else "Reply template saved."
    )
    return redirect("reply_templates:detail", pk=saved.pk)


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def template_retire(request, pk):
    template = "desk/reply_templates/retire.html"
    with one_reading():
        entry = _edit_target(request, pk)
        form = RetireTemplateForm(
            request.POST if request.method == "POST" else None,
            initial={"expected_revision": entry.revision},
        )
        context = _form_context(form, entry=entry, title=RETIRE_TITLE, submit_label=RETIRE_TITLE)
        if not form.is_valid():
            return render(request, template, context)

    try:
        services.retire(actor=request.user, template_id=pk, **form.cleaned_data)
    except ReplyTemplate.DoesNotExist:
        raise Http404 from None
    except ValidationError as exc:
        return _render_refusal(request, template, context, exc)
    messages.success(request, "Reply template retired.")
    return redirect("reply_templates:detail", pk=pk)
