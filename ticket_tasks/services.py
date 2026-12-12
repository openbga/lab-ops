"""Ticket-first task changes. Automatic tasks share intake or the decision transaction."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, transaction
from django.utils import timezone

from accounts.acting import acting_change, hold_actor, try_hold_access
from core.audit import record_event, snapshot
from desk import services as desk
from desk.models import ServiceRequest
from desk.selectors import locked_in_scope
from jobs.actor import is_system_account
from jobs.locks import is_lock_unavailable, share_lock
from request_forms.models import RequestTemplate
from request_forms.services import require_setup
from taxonomy.models import RequestCategory
from teams.models import Team

from . import selectors
from .models import Outcome, Plan, Recipe, Task

BUSY = "Someone is changing the task assignment or category. Try again shortly."


def _hold(category_id, *team_ids, assignee_id=None):
    # We already hold the ticket or form. Never wait for an access or directory change
    # that could be waiting for it. Read the category after taking its share lock.
    if assignee_id and not try_hold_access([assignee_id]):
        raise ValidationError(BUSY)
    try:
        share_lock(RequestCategory, [category_id], nowait=True)
        share_lock(Team, team_ids, nowait=True)
    except OperationalError as exc:
        if is_lock_unavailable(exc):
            raise ValidationError(BUSY) from exc
        raise


def _check_owner(team_id, assignee_id, *, ticket=None):
    if not Team.objects.filter(pk=team_id, is_active=True).exists():
        raise ValidationError({"assign_to": "Choose an active team."})
    if ticket and ticket.category.is_restricted and team_id != ticket.team_id:
        raise ValidationError(
            {"assign_to": "Choose the team responsible for this restricted ticket."}
        )
    if (
        assignee_id
        and not selectors.members(team_id, ticket=ticket).filter(pk=assignee_id).exists()
    ):
        raise ValidationError(
            {"assign_to": "Choose an active staff member of the team with access."}
        )


@transaction.atomic
def save_recipe(
    *,
    actor,
    template_id,
    expected_revision,
    title,
    team=None,
    assignee=None,
    note="",
    after_approval=False,
    active=True,
    key="",
    recipe_id=None,
    reason="",
):
    actor = hold_actor(actor)
    if actor is None or is_system_account(actor):
        raise PermissionDenied
    require_setup(actor)
    template = RequestTemplate.objects.select_for_update().get(pk=template_id)
    if template.revision != expected_revision:
        raise ValidationError("The ticket form changed. Reload and review it.")
    reason = reason.strip()
    if recipe_id is None:
        recipe = Recipe(template=template, key=key.strip())
        before = {}
    else:
        recipe = template.task_recipes.select_for_update().get(pk=recipe_id)
        if not reason:
            raise ValidationError({"reason": "Explain why you are changing this task."})
        if key and key.strip() != recipe.key:
            raise ValidationError({"key": "The key is permanent."})
        before = snapshot(recipe)

    recipe.title, recipe.note = title.strip(), note.strip()
    recipe.team, recipe.assignee = team, assignee
    recipe.after_approval, recipe.active = after_approval, active
    _hold(template.category_id, recipe.team_id, assignee_id=recipe.assignee_id)
    if recipe.team_id:
        if template.category.is_restricted:
            raise ValidationError({"assign_to": "For a restricted form, use the ticket team."})
        _check_owner(recipe.team_id, recipe.assignee_id)
    elif assignee is not None:
        raise ValidationError({"assign_to": "Choose the person's team."})
    recipe.full_clean()
    if before == snapshot(recipe):
        raise ValidationError("Change at least one detail.")
    if before:
        recipe.revision += 1
    recipe.save()
    template.revision += 1
    template.save(update_fields=["revision"])
    record_event(
        actor=actor,
        action="task_recipe.changed" if before else "task_recipe.created",
        obj=recipe,
        before=before,
        after=snapshot(recipe),
        reason=reason,
    )
    return recipe


def _workable(ticket, expected_revision):
    if ticket.revision != expected_revision:
        raise ValidationError(desk.STALE)
    if ticket.status not in desk.ENTRY_STATUSES:
        raise ValidationError("Reopen the ticket before changing tasks.")


def _create(ticket, actor, **fields):
    task = Task(ticket=ticket, created_by=actor, **fields)
    task.full_clean()
    task.save()
    desk.record_related_event(actor=actor, request=ticket, action="task_added", task_id=task.pk)
    if task.assignee_id:
        from .hooks import assigned

        assigned(ticket, task)
    return task


@acting_change
def add(*, actor, ticket, expected_revision, title, team, assignee=None, due_date=None, note=""):
    ticket, actor = desk.locked_staff_request(actor, ticket.pk)
    if team is None or team.pk is None or (assignee is not None and assignee.pk is None):
        raise ValidationError({"assign_to": "Choose a team or a person."})
    person_id = assignee.pk if assignee else None
    _hold(ticket.category_id, ticket.team_id, team.pk, assignee_id=person_id)
    if not selectors.can_add(actor, ticket):
        raise PermissionDenied
    _workable(ticket, expected_revision)
    _check_owner(team.pk, person_id, ticket=ticket)
    return _create(
        ticket,
        actor,
        title=title.strip(),
        team_id=team.pk,
        assignee_id=person_id,
        due_date=due_date,
        note=note.strip(),
    )


@acting_change
def finish(*, actor, ticket, task_id, expected_revision, outcome, result):
    from approvals.selectors import work_tickets

    actor = desk.current_staff(actor)
    ticket = locked_in_scope(work_tickets(actor), ticket.pk)
    task = selectors.visible(actor).select_for_update(of=("self",)).get(ticket=ticket, pk=task_id)
    task.ticket = ticket
    _hold(ticket.category_id, task.team_id)
    if not work_tickets(actor).filter(pk=ticket.pk).exists():
        raise ServiceRequest.DoesNotExist
    if not selectors.can_finish(actor, ticket, task):
        raise PermissionDenied
    _workable(ticket, expected_revision)
    if task.outcome:
        raise ValidationError("This task has already ended.")
    if outcome not in Outcome.values:
        raise ValidationError({"outcome": "Choose Done or Cancelled."})
    if not (result or "").strip():
        raise ValidationError({"result": "Describe what you did or why you cancelled."})
    task.outcome, task.result = outcome, result.strip()
    task.finished_by, task.finished_at = actor, timezone.now()
    task.save(update_fields=["outcome", "result", "finished_by", "finished_at"])
    desk.record_related_event(
        actor=actor, request=ticket, action=f"task_{outcome}", task_id=task.pk
    )
    return task


def ensure_resolvable(ticket):
    """Called under the same ticket lock as add and finish."""
    if ticket.tasks.filter(outcome="").exists():
        raise ValidationError("Finish or cancel all tasks before resolving this ticket.")


def _spawn(ticket, actor, plan):
    if ticket.status not in desk.ENTRY_STATUSES:
        raise ValidationError("Reopen the ticket before starting tasks.")
    team_id, assignee_id = plan.team_id or ticket.team_id, plan.assignee_id
    _hold(ticket.category_id, ticket.team_id, team_id, assignee_id=assignee_id)
    # A named destination can stop being eligible after setup. Keep the requirement
    # visible on the ticket, without granting anyone access through a stale assignment.
    ticket.category = RequestCategory.objects.get(pk=ticket.category_id)
    try:
        _check_owner(team_id, assignee_id, ticket=ticket)
    except ValidationError:
        team_id, assignee_id = ticket.team_id, None
    _create(
        ticket,
        actor,
        plan=plan,
        title=plan.title,
        note=plan.note,
        team_id=team_id,
        assignee_id=assignee_id,
    )


def start(ticket, actor):
    """After intake routing, while the filled form definition is still held."""
    if not desk.created_in_current_transaction(ticket):
        raise RuntimeError("Tasks must share the ticket's creation transaction.")
    if not hasattr(ticket, "filled_form"):
        return
    template_id = ticket.filled_form.template_id
    for recipe in Recipe.objects.filter(template_id=template_id, active=True):
        plan = Plan.objects.create(
            ticket=ticket,
            recipe=recipe,
            key=recipe.key,
            title=recipe.title,
            note=recipe.note,
            revision=recipe.revision,
            team_id=recipe.team_id,
            assignee_id=recipe.assignee_id,
            after_approval=recipe.after_approval,
        )
        if not plan.after_approval:
            _spawn(ticket, actor, plan)


def approved(ticket, actor):
    """Final approval under the ticket lock. An appeal never repeats earlier work."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Tasks must share the decision transaction.")
    for plan in ticket.task_plans.filter(after_approval=True, task__isnull=True).order_by("pk"):
        _spawn(ticket, actor, plan)
