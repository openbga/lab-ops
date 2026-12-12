"""Organization-wide suppliers and agreements with a single supplier or client."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from attachments.limits import CEILING_BYTES


class Kind(models.TextChoices):
    SUPPLIER = "supplier", "Supplier"
    SERVICE = "service", "Service provider"
    REFERRAL = "referral", "Referral laboratory"


class Approval(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    DECLINED = "declined", "Declined"
    SUSPENDED = "suspended", "Suspended"


class Outcome(models.TextChoices):
    ACCEPTED = "accepted", "Accepted"
    CHANGES = "changes", "Changes requested"
    END = "end", "End recommended"


class Supplier(models.Model):
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    service = models.TextField(max_length=1000)
    certificate_number = models.CharField(max_length=100, blank=True)
    approval = models.CharField(max_length=10, choices=Approval.choices, default=Approval.PENDING)
    evaluated_on = models.DateField(null=True, blank=True)
    evaluation_note = models.TextField(max_length=2000, blank=True)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    retired_at = models.DateTimeField(null=True, blank=True)
    retired_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    retirement_reason = models.TextField(max_length=2000, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["name", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(name__regex=r"\S", service__regex=r"\S", kind__in=Kind.values),
                name="supplier_definition",
            ),
            models.CheckConstraint(
                condition=Q(approval__in=Approval.values)
                & (Q(approval=Approval.PENDING) | Q(evaluated_on__isnull=False)),
                name="supplier_evaluation",
            ),
            models.CheckConstraint(
                condition=Q(retired_at=None, retired_by=None, retirement_reason="")
                | Q(
                    retired_at__isnull=False,
                    retired_by__isnull=False,
                    retirement_reason__regex=r"\S",
                ),
                name="supplier_retirement",
            ),
        ]

    @property
    def number(self):
        return f"SUP-{self.pk:06d}"

    def __str__(self):
        return self.number


class Agreement(models.Model):
    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, related_name="agreements", null=True, blank=True
    )
    client = models.ForeignKey(
        "clients.Client", on_delete=models.PROTECT, related_name="agreements", null=True, blank=True
    )
    title = models.CharField(max_length=160)
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    review_due_on = models.DateField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    end_reason = models.TextField(max_length=2000, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(supplier=None, client__isnull=False, reviewer__isnull=False)
                | Q(supplier__isnull=False, client=None, reviewer=None, review_due_on=None),
                name="agreement_party",
            ),
            models.CheckConstraint(
                condition=Q(title__regex=r"\S")
                & (Q(ends_on=None) | Q(ends_on__gte=F("starts_on"))),
                name="agreement_term",
            ),
            models.CheckConstraint(
                condition=Q(ended_at=None, ended_by=None, end_reason="")
                | Q(ended_at__isnull=False, ended_by__isnull=False, end_reason__regex=r"\S"),
                name="agreement_ending",
            ),
        ]
        indexes = [
            models.Index(
                fields=["reviewer", "review_due_on"],
                condition=Q(ended_at=None, review_due_on__isnull=False),
                name="agreement_due",
            ),
        ]

    @property
    def number(self):
        return f"AGR-{self.pk:06d}"

    def __str__(self):
        return self.number


class AgreementFileManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().defer("data")


class AgreementFile(models.Model):
    agreement = models.ForeignKey(Agreement, on_delete=models.PROTECT, related_name="files")
    extension = models.CharField(max_length=8)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    data = models.BinaryField()
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    objects = AgreementFileManager()

    class Meta:
        default_permissions = ()
        base_manager_name = "objects"
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(size__gt=0, size__lte=CEILING_BYTES, sha256__regex=r"^[0-9a-f]{64}$"),
                name="agreement_file_metadata",
            )
        ]


class Review(models.Model):
    agreement = models.ForeignKey(Agreement, on_delete=models.PROTECT, related_name="reviews")
    file = models.ForeignKey(AgreementFile, on_delete=models.PROTECT, related_name="+")
    reviewed_on = models.DateField()
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(auto_now_add=True)
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    note = models.TextField(max_length=2000)
    next_due_on = models.DateField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(note__regex=r"\S", outcome__in=Outcome.values)
                & (Q(next_due_on=None) | Q(next_due_on__gt=F("reviewed_on"))),
                name="agreement_review_outcome",
            ),
        ]
