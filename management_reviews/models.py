"""Meeting records and follow-up actions. The live summaries are never stored."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class Review(models.Model):
    title = models.CharField(max_length=160)
    held_on = models.DateField()
    starts_on = models.DateField()
    ends_on = models.DateField()
    participants = models.TextField(max_length=2000)
    minutes = models.TextField(max_length=12000)
    decisions = models.TextField(max_length=8000)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-held_on", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    title__regex=r"\S",
                    participants__regex=r"\S",
                    minutes__regex=r"\S",
                    decisions__regex=r"\S",
                    starts_on__lte=F("ends_on"),
                    ends_on__lte=F("held_on"),
                ),
                name="management_review_details",
            ),
        ]

    @property
    def number(self):
        return f"MR-{self.pk:06d}"

    def __str__(self):
        return self.number


class Action(models.Model):
    review = models.ForeignKey(Review, on_delete=models.PROTECT, related_name="actions")
    description = models.TextField(max_length=2000)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    due_on = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    outcome = models.TextField(max_length=2000, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawal_reason = models.TextField(max_length=2000, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["due_on", "pk"]
        default_permissions = ()
        indexes = [
            models.Index(
                fields=["owner", "due_on"],
                condition=Q(completed_at=None, withdrawn_at=None),
                name="management_action_open_due",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(description__regex=r"\S"),
                name="management_action_description",
            ),
            models.CheckConstraint(
                condition=Q(completed_at=None, completed_by=None, outcome="")
                | Q(
                    completed_at__isnull=False,
                    completed_by__isnull=False,
                    outcome__regex=r"\S",
                    withdrawn_at=None,
                ),
                name="management_action_completion",
            ),
            models.CheckConstraint(
                condition=Q(withdrawn_at=None, withdrawn_by=None, withdrawal_reason="")
                | Q(
                    withdrawn_at__isnull=False,
                    withdrawn_by__isnull=False,
                    withdrawal_reason__regex=r"\S",
                ),
                name="management_action_withdrawal",
            ),
        ]

    @property
    def number(self):
        return f"MRA-{self.pk:06d}"

    @property
    def review_number(self):
        return f"MR-{self.review_id:06d}"

    @property
    def status(self):
        if self.completed_at:
            return "Completed"
        if self.withdrawn_at:
            return "Withdrawn"
        return "Open"

    def __str__(self):
        return self.number
