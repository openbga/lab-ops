"""Software exceptions, readiness and signed decisions. Earlier answers and attempts stay."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class _Entry(models.Model):
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True
        ordering = ["pk"]


class ValidationException(_Entry):
    version = models.ForeignKey(
        "SoftwareVersion", on_delete=models.PROTECT, related_name="exceptions"
    )
    failure = models.OneToOneField(
        "TestRun", null=True, on_delete=models.PROTECT, related_name="exception"
    )
    happened = models.TextField(max_length=2000)
    effect = models.TextField(max_length=2000)

    class Meta(_Entry.Meta):
        constraints = [
            models.CheckConstraint(
                condition=~Q(happened="") & ~Q(effect=""), name="eval_exception_complete"
            ),
        ]

    def __str__(self):
        return f"Exception {self.pk}"


class ExceptionResolution(_Entry):
    class Outcome(models.TextChoices):
        CORRECTED = "corrected", "Corrected and retested"
        ACCEPTED = "accepted", "Accepted"

    exception = models.OneToOneField(
        ValidationException, on_delete=models.PROTECT, related_name="resolution"
    )
    outcome = models.CharField(max_length=12, choices=Outcome.choices)
    correction = models.TextField(max_length=2000, blank=True)
    retest = models.ForeignKey("TestRun", null=True, on_delete=models.PROTECT, related_name="+")
    retest_note = models.TextField(max_length=2000, blank=True)
    reason = models.TextField(max_length=2000, blank=True)
    limits = models.TextField(max_length=2000, blank=True)

    class Meta(_Entry.Meta):
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(outcome="corrected", reason="", limits="")
                    & ~Q(correction="")
                    & (Q(retest__isnull=False) | ~Q(retest_note=""))
                )
                | (
                    Q(outcome="accepted", correction="", retest__isnull=True, retest_note="")
                    & ~Q(reason="")
                ),
                name="eval_resolution_complete",
            ),
        ]


class ReadinessItem(_Entry):
    version = models.ForeignKey(
        "SoftwareVersion", on_delete=models.PROTECT, related_name="readiness"
    )
    question = models.CharField(max_length=300)

    class Meta(_Entry.Meta):
        constraints = [
            models.CheckConstraint(condition=~Q(question=""), name="eval_item_required"),
            models.UniqueConstraint(fields=["version", "question"], name="eval_item_once"),
        ]


class ReadinessAnswer(_Entry):
    item = models.ForeignKey(ReadinessItem, on_delete=models.PROTECT, related_name="answers")
    note = models.TextField(max_length=2000)
    reason = models.TextField(max_length=2000, blank=True)

    class Meta(_Entry.Meta):
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(condition=~Q(note=""), name="eval_answer_required"),
        ]


class ReleaseDecision(models.Model):
    class Outcome(models.TextChoices):
        APPROVED = "approved", "Approved for use"
        LIMITED = "limited", "Approved with limits"
        REJECTED = "rejected", "Not approved"

    class Capacity(models.TextChoices):
        OWNER = "owner", "System owner"
        QUALITY = "quality", "Quality"

    version = models.ForeignKey(
        "SoftwareVersion", on_delete=models.PROTECT, related_name="decisions"
    )
    revision = models.PositiveIntegerField()
    outcome = models.CharField(max_length=12, choices=Outcome.choices)
    reason = models.TextField(max_length=2000)
    limits = models.TextField(max_length=2000, blank=True)
    owner_sign_off = models.OneToOneField(
        "core.SignOff", null=True, on_delete=models.PROTECT, related_name="+"
    )
    quality_sign_off = models.OneToOneField(
        "core.SignOff", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(reason="")
                & (
                    Q(outcome__in=["approved", "rejected"], limits="")
                    | (Q(outcome="limited") & ~Q(limits=""))
                ),
                name="eval_decision_complete",
            ),
            models.CheckConstraint(
                condition=Q(owner_sign_off__isnull=False) | Q(quality_sign_off__isnull=False),
                name="eval_decision_signed",
            ),
            models.UniqueConstraint(fields=["version", "revision"], name="eval_one_decision"),
            models.UniqueConstraint(
                fields=["version"],
                condition=Q(
                    owner_sign_off__isnull=False,
                    quality_sign_off__isnull=False,
                    outcome__in=["approved", "limited"],
                ),
                name="eval_one_release",
            ),
        ]

    @property
    def complete(self):
        return bool(self.owner_sign_off_id and self.quality_sign_off_id)

    @property
    def pending_capacity(self):
        if not self.owner_sign_off_id:
            return self.Capacity.OWNER
        if not self.quality_sign_off_id:
            return self.Capacity.QUALITY
        return None
