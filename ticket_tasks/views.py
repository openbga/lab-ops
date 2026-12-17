"""Task queues, ticket actions and administrator setup for future tickets."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from accounts.roles import require_staff
from approvals.selectors import work_tickets
from core.concurrency import one_reading, reading_account
from core.lists import list_response
from desk.forms import ticket_revision
from desk.models import ServiceRequest
from desk.selectors import staff_requests
from desk.services import ENTRY_STATUSES
from jobs.actor import is_system_account
from request_forms.models import RequestTemplate
from request_forms.services import require_setup
from teams.models import Team

from . import selectors, services
from .forms import AddForm, FinishForm, RecipeForm, TaskFilter
from .models import Recipe, Task


def queue_query(actor, *, now, team=None):
    tasks = selectors.for_team(actor, team, now=now) if team else selectors.mine(actor, now=now)
    return {
        "queryset": tasks,
        "form_class": TaskFilter,
        "search_fields": ("ticket__subject", "title", "ticket__number"),
        "filter_fields": {},
        "refine": lambda qs, data: qs.filter(is_overdue=True) if data.get("overdue") else qs,
    }


@login_required
@never_cache
def queue(request, pk=None):
    with one_reading():
        actor = reading_account(request)
        require_staff(actor)
        if is_system_account(actor):
            raise PermissionDenied
        team = get_object_or_404(Team, pk=pk) if pk is not None else None
        return list_response(
            request,
            **queue_query(actor, now=timezone.now(), team=team),
            columns={
                "ticket": ("-is_overdue", "ticket__number"),
                "title": ("-is_overdue", "title"),
                "due": ("-is_overdue", "due_date"),
                "team": ("-is_overdue", "team__name"),
                "person": ("-is_overdue", "assignee__username"),
            },
            default_sort="due",
            template="ticket_tasks/list.html",
            title=f"Team tasks · {team.name}" if team else "My tasks",
            inline=("overdue",),
            placeholder=_("Ticket number, subject or task"),
            extra={"team": team, "teams": Team.objects.all()},
        )


def _errors(form, exc):
    if not hasattr(exc, "message_dict"):
        form.add_error(None, exc)
        return
    for name, errors in exc.message_dict.items():
        form.add_error(name if name in form.fields else None, errors)


@login_required
@never_cache
def task_form(request, pk, task_id=None):
    actor = request.user
    scope = work_tickets(actor) if task_id is not None else staff_requests(actor)
    ticket = get_object_or_404(scope.select_related("category", "team"), pk=pk)
    if ticket.status not in ENTRY_STATUSES and request.method == "GET":
        raise Http404
    detail = reverse("desk:request-detail", args=[pk])
    data = request.POST if request.method == "POST" else None
    initial = {"expected_revision": ticket_revision(request, ticket)}
    task = None
    if task_id is not None:
        task = get_object_or_404(selectors.visible(actor), pk=task_id, ticket=ticket)
        if not selectors.can_finish(actor, ticket, task) or task.outcome:
            raise Http404
        title = "Finish task"
        form = FinishForm(data, initial=initial)
    else:
        if not selectors.can_add(actor, ticket):
            raise Http404
        title = "Add task"
        form = AddForm(data, ticket=ticket, initial=initial)
    if form.is_valid():
        try:
            if task:
                services.finish(actor=actor, ticket=ticket, task_id=task_id, **form.cleaned_data)
            else:
                services.add(actor=actor, ticket=ticket, **form.arguments())
        except (Task.DoesNotExist, ServiceRequest.DoesNotExist) as exc:
            raise Http404 from exc
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Task outcome recorded." if task else "Task added.")
            if task and not work_tickets(actor).filter(pk=pk).exists():
                return redirect("ticket_tasks:mine")
            return redirect(detail)
    return render(
        request,
        "ticket_tasks/form.html",
        {
            "page_title": title,
            "submit_label": title,
            "form": form,
            "cancel_url": detail + "#tasks",
            "ticket": ticket,
            "task": task,
            "crumbs": [
                ("Tickets", reverse("desk:request-list")),
                (ticket.number, detail),
                (title, None),
            ],
        },
    )


@login_required
@never_cache
def recipe_form(request, pk, edit=False):
    require_setup(request.user)
    recipe = None
    if edit:
        recipe = get_object_or_404(Recipe.objects.select_related("template__category"), pk=pk)
        template = recipe.template
    else:
        template = get_object_or_404(RequestTemplate.objects.select_related("category"), pk=pk)
    form = RecipeForm(
        request.POST if request.method == "POST" else None, template=template, recipe=recipe
    )
    detail = reverse("request_forms:template-detail", args=[template.pk])
    title = "Edit form task" if edit else "Add form task"
    if form.is_valid():
        try:
            services.save_recipe(
                actor=request.user,
                template_id=template.pk,
                recipe_id=recipe and recipe.pk,
                **form.arguments(),
            )
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Task saved for future tickets.")
            return redirect(detail)
    return render(
        request,
        "ticket_tasks/form.html",
        {
            "page_title": title,
            "submit_label": "Save changes" if edit else title,
            "form": form,
            "cancel_url": detail + "#task-recipes",
            "template": template,
            "recipe": recipe,
            "crumbs": [
                ("Ticket forms", reverse("request_forms:template-list")),
                (template.name, detail),
                (title, None),
            ],
        },
    )
