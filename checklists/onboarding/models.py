"""One fixed set of onboarding steps for a client setup or change."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class Purpose(models.TextChoices):
    SETUP = "setup", "Account setup"
    CHANGE = "change", "Account change"


class StepOutcome(models.TextChoices):
    DONE = "done", "Done"
    NA = "na", "Not applicable"


class OnboardingRun(models.Model):
    client = models.ForeignKey(
        "clients.Client", on_delete=models.PROTECT, related_name="onboarding_runs"
    )
    purpose = models.CharField(max_length=10, choices=Purpose.choices)
    title = models.CharField(max_length=160)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    cancellation_reason = models.TextField(max_length=2000, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(title__regex=r"\S", purpose__in=Purpose.values),
                name="onboarding_run_definition",
            ),
            models.CheckConstraint(
                condition=Q(closed_at=None, closed_by=None, cancellation_reason="")
                | (
                    Q(closed_at__isnull=False, closed_by__isnull=False)
                    & (Q(cancellation_reason="") | Q(cancellation_reason__regex=r"\S"))
                ),
                name="onboarding_run_closure",
            ),
        ]

    @property
    def number(self):
        return f"ONB-{self.pk:06d}"

    @property
    def status(self):
        if not self.closed_at:
            return "Open"
        return "Cancelled" if self.cancellation_reason else "Finished"

    def __str__(self):
        return self.number


class OnboardingStep(models.Model):
    run = models.ForeignKey(OnboardingRun, on_delete=models.PROTECT, related_name="steps")
    position = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=200)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    due_on = models.DateField()
    outcome = models.CharField(max_length=10, choices=StepOutcome.choices, blank=True)
    comment = models.TextField(max_length=2000, blank=True)
    recorded_at = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        ordering = ["position"]
        default_permissions = ()
        indexes = [
            models.Index(fields=["due_on"], condition=Q(outcome=""), name="onboarding_pending_due")
        ]
        constraints = [
            models.UniqueConstraint(fields=["run", "position"], name="onboarding_step_position"),
            models.CheckConstraint(
                condition=Q(position__range=(1, 30), label__regex=r"\S"),
                name="onboarding_step_definition",
            ),
            models.CheckConstraint(
                condition=Q(outcome="", comment="", recorded_at=None, recorded_by=None)
                | (
                    Q(recorded_at__isnull=False, recorded_by__isnull=False)
                    & (
                        Q(outcome=StepOutcome.DONE)
                        | Q(outcome=StepOutcome.NA, comment__regex=r"\S")
                    )
                ),
                name="onboarding_step_result",
            ),
        ]
