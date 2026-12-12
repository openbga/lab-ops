"""Software checks defined under an approved plan and the laboratory's reported results."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class ValidationTest(models.Model):
    class Kind(models.TextChoices):
        SCRIPTED = "scripted", "Scripted"
        EXPLORATORY = "exploratory", "Exploratory"

    plan = models.ForeignKey("ValidationPlan", on_delete=models.PROTECT, related_name="tests")
    source = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="+")
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    steps = models.TextField(max_length=2000, blank=True)
    expected = models.TextField(max_length=2000, blank=True)
    scope = models.TextField(max_length=2000, blank=True)
    requirements = models.ManyToManyField("Requirement", related_name="validation_tests")
    requirement_count = models.PositiveIntegerField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(requirement_count__gt=0) & ~Q(title=""),
                name="eval_test_required",
            ),
            models.CheckConstraint(
                condition=(Q(kind="scripted", scope="") & ~Q(steps="") & ~Q(expected=""))
                | (Q(kind="exploratory", steps="", expected="") & ~Q(scope="")),
                name="eval_test_kind",
            ),
        ]

    def __str__(self):
        return self.title


class TestRun(models.Model):
    test = models.ForeignKey(ValidationTest, on_delete=models.PROTECT, related_name="runs")
    passed = models.BooleanField()
    actual = models.TextField(max_length=2000)
    ran_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    ran_at = models.DateTimeField(auto_now_add=True)
    corrects = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, related_name="correction"
    )
    reason = models.TextField(max_length=2000, blank=True)
    evidence = models.ManyToManyField("ValidationEvidence", related_name="test_runs", blank=True)
    evidence_count = models.PositiveIntegerField()

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(condition=~Q(actual=""), name="eval_run_actual"),
            models.CheckConstraint(
                condition=Q(corrects__isnull=True, reason="")
                | (Q(corrects__isnull=False) & ~Q(reason="")),
                name="eval_run_reason",
            ),
        ]

    @property
    def outcome(self):
        return "Passed" if self.passed else "Failed"

    def __str__(self):
        return f"Run {self.pk}"
