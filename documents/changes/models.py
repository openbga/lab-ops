"""A stable record with one immutable plan per draft revision."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower

from documents.models import NOT_BLANK


class ChangeState(models.TextChoices):
    DRAFT = "draft", "Draft"
    APPROVED = "approved", "Approved"
    CLOSED = "closed", "Closed"
    WITHDRAWN = "withdrawn", "Withdrawn"


class ChangeRecord(models.Model):
    revision = models.PositiveIntegerField(default=1)
    state = models.CharField(max_length=12, choices=ChangeState, default=ChangeState.DRAFT)
    origin = models.ForeignKey(
        "nonconformance.CapaAction",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="changes",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    approval = models.OneToOneField(
        "core.SignOff", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    # The laboratory day used to check the effective date and all closure evidence.
    closed_on = models.DateField(null=True, blank=True)
    completion_note = models.TextField(max_length=2000, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawal_reason = models.TextField(max_length=2000, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(state=ChangeState.DRAFT, approval=None)
                | Q(state__in=[ChangeState.APPROVED, ChangeState.CLOSED], approval__isnull=False)
                | Q(state=ChangeState.WITHDRAWN),
                name="change_approval_state",
            ),
            models.CheckConstraint(
                condition=Q(
                    state=ChangeState.CLOSED,
                    closed_by__isnull=False,
                    closed_at__isnull=False,
                    closed_on__isnull=False,
                    completion_note__regex=NOT_BLANK,
                )
                | ~Q(state=ChangeState.CLOSED)
                & Q(
                    closed_by=None,
                    closed_at=None,
                    closed_on=None,
                    completion_note="",
                ),
                name="change_closure_complete",
            ),
            models.CheckConstraint(
                condition=Q(
                    state=ChangeState.WITHDRAWN,
                    withdrawn_by__isnull=False,
                    withdrawn_at__isnull=False,
                    withdrawal_reason__regex=NOT_BLANK,
                )
                | ~Q(state=ChangeState.WITHDRAWN)
                & Q(
                    withdrawn_by=None,
                    withdrawn_at=None,
                    withdrawal_reason="",
                ),
                name="change_withdrawal_complete",
            ),
        ]

    @property
    def number(self):
        return f"CHG-{self.pk:06d}"

    def __str__(self):
        return self.number


class ChangePlan(models.Model):
    record = models.ForeignKey(ChangeRecord, on_delete=models.PROTECT, related_name="plans")
    number = models.PositiveIntegerField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    title = models.CharField(max_length=160)
    description = models.TextField(max_length=2000)
    rationale = models.TextField(max_length=2000)
    impact = models.TextField(max_length=2000)
    approver = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    effective_on = models.DateField()
    deviation = models.BooleanField(default=False)
    justification = models.TextField(max_length=2000, blank=True)
    ends_on = models.DateField(null=True, blank=True)
    scope_limit = models.TextField(max_length=500, blank=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["record", "number"], name="change_plan_once"),
            models.CheckConstraint(
                condition=Q(
                    title__regex=NOT_BLANK,
                    description__regex=NOT_BLANK,
                    rationale__regex=NOT_BLANK,
                    impact__regex=NOT_BLANK,
                ),
                name="change_plan_complete",
            ),
            models.CheckConstraint(
                condition=Q(deviation=False, justification="", ends_on=None, scope_limit="")
                | Q(deviation=True, justification__regex=NOT_BLANK)
                & (
                    Q(ends_on__isnull=False, ends_on__gte=F("effective_on"))
                    | Q(ends_on=None, scope_limit__regex=NOT_BLANK)
                ),
                name="change_deviation_limit",
            ),
        ]


class ChangeDocument(models.Model):
    plan = models.ForeignKey(ChangePlan, on_delete=models.PROTECT, related_name="documents")
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    number = models.CharField(max_length=40)
    title = models.CharField(max_length=200)
    version = models.ForeignKey(
        "documents.Version", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["number", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["plan", "document"], name="change_document_once")
        ]


class TrainingNeed(models.Model):
    plan = models.ForeignKey(ChangePlan, on_delete=models.PROTECT, related_name="training")
    topic = models.CharField(max_length=200)
    evidence = models.ForeignKey(
        "training.TrainingRevision",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint("plan", Lower("topic"), name="change_topic_once"),
            models.CheckConstraint(
                condition=Q(topic__regex=NOT_BLANK), name="change_topic_required"
            ),
        ]
