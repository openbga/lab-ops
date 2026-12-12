"""The form's editable task list, the list saved at intake and the work itself."""

from django.conf import settings
from django.db import models
from django.db.models import Q

USER = settings.AUTH_USER_MODEL


class TaskDefinition(models.Model):
    key = models.SlugField(max_length=60)
    title = models.CharField(max_length=120)
    note = models.TextField(blank=True)
    # No named team means the ticket's team at the point the task starts.
    team = models.ForeignKey("teams.Team", models.PROTECT, null=True, blank=True, related_name="+")
    assignee = models.ForeignKey(USER, models.PROTECT, null=True, blank=True, related_name="+")
    after_approval = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True


class Recipe(TaskDefinition):
    template = models.ForeignKey(
        "request_forms.RequestTemplate", models.PROTECT, related_name="task_recipes"
    )
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["template", "key"], name="task_recipe_key"),
            models.CheckConstraint(
                condition=Q(assignee=None) | Q(team__isnull=False), name="task_recipe_team"
            ),
        ]


class Plan(TaskDefinition):
    ticket = models.ForeignKey("desk.ServiceRequest", models.PROTECT, related_name="task_plans")
    recipe = models.ForeignKey(Recipe, models.PROTECT, related_name="plans")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["ticket", "recipe"], name="task_plan_once"),
            models.UniqueConstraint(fields=["ticket", "key"], name="task_plan_key"),
        ]


class Outcome(models.TextChoices):
    DONE = "done", "Done"
    CANCELLED = "cancelled", "Cancelled"


class Task(models.Model):
    ticket = models.ForeignKey("desk.ServiceRequest", models.PROTECT, related_name="tasks")
    plan = models.OneToOneField(Plan, models.PROTECT, blank=True, null=True, related_name="task")
    title = models.CharField(max_length=120)
    note = models.TextField(blank=True)
    team = models.ForeignKey("teams.Team", models.PROTECT, related_name="+")
    assignee = models.ForeignKey(USER, models.PROTECT, null=True, blank=True, related_name="+")
    due_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(USER, models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    outcome = models.CharField(max_length=10, choices=Outcome.choices, blank=True)
    result = models.TextField(blank=True)
    finished_by = models.ForeignKey(USER, models.PROTECT, null=True, blank=True, related_name="+")
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(
                fields=[owner, "due_date"], condition=Q(outcome=""), name=f"task_open_{owner}"
            )
            for owner in ("team", "assignee", "ticket")
        ]
        constraints = [
            models.CheckConstraint(condition=Q(title__regex=r"\S"), name="task_has_title"),
            models.CheckConstraint(
                condition=Q(outcome="", result="", finished_by=None, finished_at=None)
                | Q(
                    outcome__in=Outcome.values,
                    result__regex=r"\S",
                    finished_by__isnull=False,
                    finished_at__isnull=False,
                ),
                name="task_has_result",
            ),
        ]
