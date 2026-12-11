"""What the laboratory plans to check, and the files it relies on as evidence."""

from django.conf import settings
from django.db import models
from django.db.models import Q

from attachments.limits import CEILING_BYTES


class ValidationEvidence(models.Model):
    """An immutable upload. Authorize downloads through its requirement or run."""

    original_name = models.CharField(max_length=200)
    extension = models.CharField(max_length=8)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(size__gt=0, size__lte=CEILING_BYTES), name="eval_evidence_size"
            ),
        ]

    def __str__(self):
        return f"Evidence {self.pk}"

    @property
    def download_name(self):
        return f"evidence-{self.pk}.{self.extension}"


class ValidationEvidenceBlob(models.Model):
    evidence = models.OneToOneField(
        ValidationEvidence, primary_key=True, on_delete=models.PROTECT, related_name="blob"
    )
    data = models.BinaryField()


class ValidationPlan(models.Model):
    version = models.ForeignKey("SoftwareVersion", on_delete=models.PROTECT, related_name="plans")
    number = models.PositiveIntegerField()
    source = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="+")
    approach = models.TextField(max_length=2000, blank=True)
    reason = models.TextField(max_length=2000, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    sign_off = models.OneToOneField(
        "core.SignOff", on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["version", "number"], name="eval_plan_number"),
            models.UniqueConstraint(
                fields=["version"], condition=Q(sign_off__isnull=True), name="eval_one_draft"
            ),
            models.CheckConstraint(
                condition=Q(number=1) | (Q(number__gt=1, source__isnull=False) & ~Q(reason="")),
                name="eval_plan_revision",
            ),
        ]

    def __str__(self):
        return f"Validation plan {self.number}"

    @property
    def is_approved(self):
        return self.sign_off_id is not None


class Requirement(models.Model):
    class Method(models.TextChoices):
        TEST = "test", "Laboratory test"
        SUPPLIER = "supplier", "Supplier evidence"
        EARLIER = "earlier", "Earlier validation"
        NO_TEST = "no_test", "No test"

    plan = models.ForeignKey(ValidationPlan, on_delete=models.PROTECT, related_name="requirements")
    source = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="+")
    description = models.TextField(max_length=2000)
    risk_level = models.ForeignKey("RiskLevel", on_delete=models.PROTECT)
    method = models.CharField(max_length=12, choices=Method.choices)
    rationale = models.TextField(max_length=2000, blank=True)
    evidence = models.ForeignKey(ValidationEvidence, on_delete=models.PROTECT, null=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(method="test", evidence__isnull=True)
                | (
                    ~Q(rationale="")
                    & (
                        Q(method="no_test", evidence__isnull=True)
                        | Q(method__in=["supplier", "earlier"], evidence__isnull=False)
                    )
                ),
                name="eval_requirement_method",
            ),
            models.CheckConstraint(condition=~Q(description=""), name="eval_requirement_text"),
        ]

    def __str__(self):
        return self.description
