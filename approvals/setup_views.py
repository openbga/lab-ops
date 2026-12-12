"""Administrators configure and try future approvals on a ticket form."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from core.concurrency import one_reading, reading_account
from request_forms.models import RequestTemplate
from request_forms.services import require_setup

from .models import Step
from .setup import may_edit, save_step
from .setup_forms import StepForm, TrialForm
from .setup_summary import plan, try_steps


def _context(template, form, title, submit):
    detail = reverse("request_forms:template-detail", args=[template.pk])
    return {
        "page_title": title,
        "template": template,
        "form": form,
        "cancel_url": detail,
        "submit_label": submit,
        "crumbs": [
            ("Ticket forms", reverse("request_forms:template-list")),
            (template.name, detail),
            (title, None),
        ],
    }


@login_required
def step_add(request, pk):
    require_setup(request.user)
    template = get_object_or_404(RequestTemplate.objects.select_related("category"), pk=pk)
    return _edit(request, template)


@login_required
def step_edit(request, pk):
    require_setup(request.user)
    step = get_object_or_404(Step.objects.select_related("template__category"), pk=pk)
    if not may_edit(request.user, step):
        raise Http404
    return _edit(request, step.template, step)


def _edit(request, template, step=None):
    form = StepForm(request, template, step)
    context = _context(
        template,
        form,
        "Edit approval step" if step else "Add approval step",
        "Save changes" if step else "Add approval step",
    )
    if form.is_valid():
        try:
            save_step(
                actor=request.user,
                template_id=template.pk,
                step_id=step and step.pk,
                **form.arguments(),
            )
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for name, errors in exc.message_dict.items():
                    form.add_error(name if name in form.fields else None, errors)
            else:
                form.add_error(None, exc)
        else:
            messages.success(request, "Approval step saved for future tickets.")
            return redirect(context["cancel_url"])
    return render(request, "approvals/setup_form.html", context)


@transaction.non_atomic_requests
@login_required
@never_cache
def trial(request, pk):
    with one_reading():
        require_setup(reading_account(request))
        template = get_object_or_404(RequestTemplate.objects.select_related("category"), pk=pk)
        current = plan(request.user, template, trial=True)
        form = TrialForm(request, template, current)
        context = _context(template, form, "Try approvals", "Try approvals")
        if form.is_valid():
            context["results"] = try_steps(template, current["rows"], form.facts)
        return render(request, "approvals/setup_trial.html", context)
