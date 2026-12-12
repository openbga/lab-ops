"""Fixed checklist schedules, dated runs and the full sequence of results."""

from django.conf import settings
from django.db import models
from django.db.models import Q

from .onboarding.models import OnboardingRun as OnboardingRun
from .onboarding.models import OnboardingStep as OnboardingStep


class Frequency(models.TextChoices):
    DAILY = "daily", "Daily"
    WEEKLY = "weekly", "Weekly"
    MONTHLY = "monthly", "Monthly"


class Outcome(models.TextChoices):
    DONE = "done", "Done"
    FAILED = "failed", "Failed"
    NA = "na", "Not applicable"


class ChecklistTemplate(models.Model):
    title = models.CharField(max_length=160)
    items = models.JSONField()
    frequency = models.CharField(max_length=10, choices=Frequency.choices)
    first_due_on = models.DateField()
    person = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    team = models.ForeignKey(
        "teams.Team", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    document = models.ForeignKey(
        "documents.Document", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    retired_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    retired_at = models.DateTimeField(null=True, blank=True)
    retirement_reason = models.TextField(max_length=2000, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["title", "pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(title__regex=r"\S", frequency__in=Frequency.values),
                name="checklist_template_details",
            ),
            models.CheckConstraint(
                condition=Q(person=None, team__isnull=False) | Q(person__isnull=False, team=None),
                name="checklist_template_assignment",
            ),
            models.CheckConstraint(
                condition=Q(retired_at=None, retired_by=None, retirement_reason="")
                | Q(
                    retired_at__isnull=False,
                    retired_by__isnull=False,
                    retirement_reason__regex=r"\S",
                ),
                name="checklist_template_retirement",
            ),
        ]

    @property
    def number(self):
        return f"CLT-{self.pk:06d}"

    def __str__(self):
        return self.number


class ChecklistRun(models.Model):
    template = models.ForeignKey(ChecklistTemplate, on_delete=models.PROTECT, related_name="runs")
    due_on = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revision = models.PositiveIntegerField(default=1)
    sign_off = models.OneToOneField(
        "core.SignOff", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.TextField(max_length=2000, blank=True)

    class Meta:
        ordering = ["due_on", "pk"]
        default_permissions = ()
        indexes = [
            models.Index(
                fields=["due_on"],
                condition=Q(sign_off=None, cancelled_at=None),
                name="checklist_run_open_due",
            ),
        ]
        constraints = [
            models.UniqueConstraint(fields=["template", "due_on"], name="checklist_run_due"),
            models.CheckConstraint(
                condition=Q(cancelled_at=None, cancelled_by=None, cancel_reason="")
                | Q(
                    cancelled_at__isnull=False,
                    cancelled_by__isnull=False,
                    cancel_reason__regex=r"\S",
                    sign_off=None,
                ),
                name="checklist_run_cancellation",
            ),
        ]

    @property
    def number(self):
        return f"RUN-{self.pk:06d}"

    @property
    def status(self):
        if self.sign_off_id:
            return "Signed"
        if self.cancelled_at:
            return "Cancelled"
        return "Open"

    def __str__(self):
        return self.number


class ItemResult(models.Model):
    run = models.ForeignKey(ChecklistRun, on_delete=models.PROTECT, related_name="results")
    position = models.PositiveSmallIntegerField()
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    comment = models.TextField(max_length=2000, blank=True)
    reason = models.TextField(max_length=2000, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "-pk"]
        default_permissions = ()
        indexes = [models.Index(fields=["run", "position", "-id"], name="checklist_latest_result")]
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome=Outcome.DONE)
                | Q(outcome__in=[Outcome.FAILED, Outcome.NA], comment__regex=r"\S"),
                name="checklist_result_details",
            ),
        ]


class FollowUp(models.Model):
    result = models.OneToOneField(ItemResult, on_delete=models.PROTECT, related_name="follow_up")
    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    nonconformance = models.ForeignKey(
        "nonconformance.Nonconformance",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(ticket=None, nonconformance__isnull=False)
                | Q(ticket__isnull=False, nonconformance=None),
                name="checklist_followup_target",
            ),
        ]
