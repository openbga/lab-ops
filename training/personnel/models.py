"""A person's assignments and credentials, with immutable copies of uploaded evidence."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from attachments.limits import CEILING_BYTES


class PersonnelFile(models.Model):
    person = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="personnel_file"
    )
    supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    position_version = models.ForeignKey(
        "documents.Version", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~Q(supervisor=F("person")), name="personnel_distinct_supervisor"
            ),
        ]


class CredentialKind(models.TextChoices):
    LICENCE = "licence", "Licence"
    CERTIFICATION = "certification", "Certification"
    DEGREE = "degree", "Degree"
    OTHER = "other", "Other"


class Credential(models.Model):
    person = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="credentials"
    )
    kind = models.CharField(max_length=20, choices=CredentialKind.choices)
    name = models.CharField(max_length=160)
    issuer = models.CharField(max_length=160)
    identifier = models.CharField(max_length=100, blank=True)
    issued_on = models.DateField()
    valid_until = models.DateField(null=True, blank=True)
    evidence = models.ForeignKey(
        "CredentialFile", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    withdrawal_reason = models.TextField(max_length=2000, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=CredentialKind.values, name__regex=r"\S", issuer__regex=r"\S")
                & (Q(valid_until__isnull=True) | Q(valid_until__gte=F("issued_on"))),
                name="credential_facts",
            ),
            models.CheckConstraint(
                condition=Q(
                    withdrawn_at__isnull=True, withdrawn_by__isnull=True, withdrawal_reason=""
                )
                | Q(
                    withdrawn_at__isnull=False,
                    withdrawn_by__isnull=False,
                    withdrawal_reason__regex=r"\S",
                ),
                name="credential_withdrawal",
            ),
        ]
        indexes = [
            models.Index(
                fields=["valid_until"],
                condition=Q(withdrawn_at__isnull=True, valid_until__isnull=False),
                name="credential_due",
            )
        ]

    @property
    def number(self):
        return f"CRD-{self.pk:06d}"


class CredentialFileManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().defer("data")


class CredentialFile(models.Model):
    credential = models.ForeignKey(Credential, on_delete=models.PROTECT, related_name="files")
    extension = models.CharField(max_length=8)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    data = models.BinaryField()
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    objects = CredentialFileManager()

    class Meta:
        base_manager_name = "objects"
        constraints = [
            models.CheckConstraint(
                condition=Q(size__gt=0, size__lte=CEILING_BYTES, sha256__regex=r"^[0-9a-f]{64}$"),
                name="credential_file_metadata",
            )
        ]
