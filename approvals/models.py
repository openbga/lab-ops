"""An administrator's current plan for future tickets raised on one form."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class Step(models.Model):
    template = models.ForeignKey(
        "request_forms.RequestTemplate", on_delete=models.PROTECT, related_name="approval_steps"
    )
    key = models.SlugField(max_length=60)
    position = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=120)
    instructions = models.TextField()
    client_approval = models.BooleanField(default=False)
    require_signature = models.BooleanField(default=False, db_default=False)
    amount_field = models.ForeignKey(
        "request_forms.TemplateField", null=True, blank=True, on_delete=models.PROTECT
    )
    margin = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    people = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="+")
    team = models.ForeignKey("teams.Team", null=True, blank=True, on_delete=models.PROTECT)
    conditions = models.JSONField(default=dict, blank=True)
    table = models.ForeignKey(
        "decision_tables.DecisionTable", null=True, blank=True, on_delete=models.PROTECT
    )
    target_hours = models.PositiveIntegerField(null=True, blank=True)
    calendar = models.ForeignKey(
        "service_levels.BusinessCalendar", null=True, blank=True, on_delete=models.PROTECT
    )
    reminder_hours = models.PositiveIntegerField(null=True, blank=True)
    active = models.BooleanField(default=True)
    preset = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ("position", "pk")
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=~Q(client_approval=True, require_signature=True),
                name="approval_step_staff_signature",
            ),
            models.CheckConstraint(
                condition=Q(client_approval=True, team__isnull=True, table__isnull=True)
                | Q(client_approval=False, amount_field__isnull=True),
                name="approval_step_client",
            ),
            models.CheckConstraint(
                condition=Q(margin__isnull=True) | Q(amount_field__isnull=False, margin__gte=0),
                name="approval_step_margin",
            ),
            models.UniqueConstraint(fields=["template", "key"], name="approval_step_key"),
            models.UniqueConstraint(
                fields=["template", "position"], condition=Q(active=True), name="approval_step_slot"
            ),
            models.CheckConstraint(
                condition=Q(position__range=(1, 3)), name="approval_step_up_to_three"
            ),
            models.CheckConstraint(
                condition=Q(target_hours__isnull=False, target_hours__gt=0)
                | Q(target_hours__isnull=True, calendar__isnull=True),
                name="approval_step_target",
            ),
            models.CheckConstraint(
                condition=Q(reminder_hours__isnull=True) | Q(reminder_hours__gt=0),
                name="approval_step_reminder",
            ),
            models.CheckConstraint(
                condition=Q(team__isnull=True) | Q(table__isnull=True),
                name="approval_step_approver_source",
            ),
        ]

    def __str__(self):
        return self.name


from .reminders import Reminder  # noqa: E402,F401
from .runtime_models import Attempt, Current, End, Outcome, Slot, State  # noqa: E402,F401
