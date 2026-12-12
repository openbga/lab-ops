"""Laboratory-wide schedule and the occurrences already handed to the outbox."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class ReminderPolicy(models.Model):
    """Both intervals empty, or no row, keeps the job off."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    ahead_days = models.PositiveSmallIntegerField(null=True, blank=True)
    repeat_days = models.PositiveSmallIntegerField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="due_policy_single_row"),
            models.CheckConstraint(
                condition=Q(ahead_days__isnull=True, repeat_days__isnull=True)
                | Q(
                    ahead_days__isnull=False,
                    repeat_days__isnull=False,
                    ahead_days__range=(0, 365),
                    repeat_days__range=(1, 365),
                ),
                name="due_policy_intervals",
            ),
        ]

    @property
    def enabled(self):
        return self.ahead_days is not None


class Reminder(models.Model):
    """One personal reminder per interval, or one escalation across all supervisors.

    A null owner identifies the escalation. The outbox holds the actual recipient.
    Day zero covers the full advance window. Positive days identify the first
    day of an overdue interval relative to the work's date.
    """

    kind = models.CharField(max_length=40)
    identity = models.CharField(max_length=100)
    deadline = models.DateField()
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    day = models.PositiveIntegerField()
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("kind", "identity", "deadline", "owner", "day"),
                nulls_distinct=False,
                name="due_reminder_once",
            ),
            models.CheckConstraint(
                condition=Q(owner__isnull=False) | Q(day=0), name="due_escalate_once"
            ),
        ]
