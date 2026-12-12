"""Software register. Each version preserves the complete intended use at that time."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower


class RiskLevel(models.Model):
    name = models.CharField(max_length=80)
    description = models.TextField(max_length=2000, blank=True)
    rank = models.PositiveSmallIntegerField()
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["rank", "pk"]
        constraints = [
            models.UniqueConstraint(Lower("name"), name="eval_risk_name"),
            models.UniqueConstraint(
                fields=["rank"], condition=Q(is_active=True), name="eval_risk_rank"
            ),
            models.CheckConstraint(condition=Q(rank__gt=0), name="eval_positive_rank"),
        ]

    def __str__(self):
        return self.name


class SoftwareSystem(models.Model):
    name = models.CharField(max_length=200)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="software_systems"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revision = models.PositiveIntegerField(default=1)
    review_months = models.PositiveSmallIntegerField(null=True, blank=True)
    retired_on = models.DateField(null=True, blank=True)
    retired_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    retirement_reason = models.TextField(max_length=2000, blank=True)
    records_location = models.TextField(max_length=2000, blank=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(Lower("name"), name="eval_system_name"),
            models.CheckConstraint(
                condition=Q(
                    retired_on__isnull=True,
                    retired_by__isnull=True,
                    retirement_reason="",
                    records_location="",
                )
                | (
                    Q(retired_on__isnull=False, retired_by__isnull=False)
                    & ~Q(retirement_reason="")
                    & ~Q(records_location="")
                ),
                name="eval_retirement_complete",
            ),
            models.CheckConstraint(
                condition=Q(review_months__isnull=True) | Q(review_months__gt=0),
                name="eval_review_months",
            ),
        ]

    @property
    def is_retired(self):
        return self.retired_on is not None

    @property
    def approved(self):
        return next(
            (v for v in self.versions.all() if v.status == SoftwareVersion.Status.APPROVED), None
        )

    @property
    def candidate(self):
        return next(
            (v for v in self.versions.all() if v.status == SoftwareVersion.Status.VALIDATING), None
        )

    @property
    def retired_versions(self):
        return [v for v in self.versions.all() if v.status == SoftwareVersion.Status.RETIRED]

    def __str__(self):
        return self.name


class SoftwareVersion(models.Model):
    class Status(models.TextChoices):
        VALIDATING = "validating", "Under validation"
        APPROVED = "approved", "Approved for use"
        RETIRED = "retired", "Retired"

    system = models.ForeignKey(SoftwareSystem, on_delete=models.PROTECT, related_name="versions")
    label = models.CharField(max_length=100)
    supplier = models.CharField(max_length=200)
    intended_use = models.TextField(max_length=2000)
    configuration = models.TextField(max_length=2000)
    connections = models.TextField(max_length=2000, blank=True)
    risk_level = models.ForeignKey(RiskLevel, on_delete=models.PROTECT)
    risk_reason = models.TextField(max_length=2000)
    changes = models.TextField(max_length=2000, blank=True)
    previous = models.ForeignKey(
        "self", on_delete=models.PROTECT, related_name="successors", null=True, blank=True
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.VALIDATING)
    approved_on = models.DateField(null=True, blank=True)
    retired_on = models.DateField(null=True, blank=True)
    limits = models.TextField(max_length=2000, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["system"], condition=Q(status="validating"), name="eval_one_validating"
            ),
            models.UniqueConstraint(
                fields=["system"], condition=Q(status="approved"), name="eval_one_approved"
            ),
            models.CheckConstraint(
                condition=Q(
                    status="validating",
                    approved_on__isnull=True,
                    retired_on__isnull=True,
                    limits="",
                )
                | Q(status="approved", approved_on__isnull=False, retired_on__isnull=True)
                | Q(status="retired", retired_on__isnull=False),
                name="eval_version_dates",
            ),
            models.CheckConstraint(
                condition=Q(previous__isnull=True) | ~Q(changes=""), name="eval_change_summary"
            ),
        ]

    def __str__(self):
        return self.label
