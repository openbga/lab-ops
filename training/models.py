"""A record groups immutable revisions. Each has its own roster and at most one review."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from documents.services import add_months

MAX_ATTENDEES = 200


class TrainingType(models.TextChoices):
    GENERAL = "general", "General"
    BLOODBORNE = "bloodborne", "Bloodborne pathogens"
    SHIPPING = "shipping", "Hazardous materials shipping"
    PRIVACY = "privacy", "Privacy"
    SECURITY = "security", "Security awareness"


class TrainingRecord(models.Model):
    """Stable identity for links, the audit trail and the lock taken before appending."""

    created_at = models.DateTimeField(auto_now_add=True)


class TrainingRevision(models.Model):
    record = models.ForeignKey(TrainingRecord, on_delete=models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_name = models.CharField(max_length=301)
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField(max_length=2000, blank=True)

    kind = models.CharField(max_length=20, choices=TrainingType.choices)
    topic = models.CharField(max_length=200, blank=True)
    version = models.ForeignKey(
        "documents.Version", null=True, blank=True, on_delete=models.PROTECT
    )
    completed_on = models.DateField()
    method = models.CharField(max_length=150)
    trainer = models.CharField(max_length=300)
    attendee_count = models.PositiveIntegerField()
    expires_on = models.DateField(null=True, blank=True)
    repeat_months = models.PositiveSmallIntegerField(null=True, blank=True)
    summary = models.TextField(max_length=2000, blank=True)
    trainer_qualifications = models.TextField(max_length=2000, blank=True)
    materials = models.TextField(max_length=2000, blank=True)
    trainer_address = models.TextField(max_length=2000, blank=True)
    certification = models.TextField(max_length=2000, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["record", "number"], name="training_revision_once"),
            models.CheckConstraint(
                condition=(Q(number=1, reason="") | Q(number__gt=1, reason__regex=r"\S")),
                name="training_correction_reason",
            ),
            models.CheckConstraint(
                condition=Q(kind__in=TrainingType.values, attendee_count__range=(1, MAX_ATTENDEES))
                & Q(method__regex=r"\S", trainer__regex=r"\S", recorded_name__regex=r"\S")
                & (Q(topic__regex=r"\S") | Q(version__isnull=False)),
                name="training_facts",
            ),
            models.CheckConstraint(
                condition=(Q(repeat_months__isnull=True) | Q(expires_on__isnull=True))
                & (Q(expires_on__isnull=True) | Q(expires_on__gt=F("completed_on")))
                & (Q(repeat_months__isnull=True) | Q(repeat_months__range=(1, 1200))),
                name="training_next_date",
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind__in=[TrainingType.GENERAL, TrainingType.SHIPPING])
                    | Q(summary__regex=r"\S")
                )
                & (
                    Q(kind=TrainingType.BLOODBORNE, trainer_qualifications__regex=r"\S")
                    | (~Q(kind=TrainingType.BLOODBORNE) & Q(trainer_qualifications=""))
                )
                & (
                    Q(
                        kind=TrainingType.SHIPPING,
                        trainer_address__regex=r"\S",
                        materials__regex=r"\S",
                        certification__regex=r"\S",
                    )
                    | (
                        ~Q(kind=TrainingType.SHIPPING)
                        & Q(trainer_address="", materials="", certification="")
                    )
                ),
                name="training_kind_details",
            ),
        ]

    @property
    def next_on(self):
        return (
            add_months(self.completed_on, self.repeat_months)
            if self.repeat_months
            else self.expires_on
        )

    @property
    def revision(self):
        # An odd token for a new roster, the next even token for its review. Neither
        # operation has to update a mutable pointer to the current revision.
        return 2 * self.number - 1 + int(hasattr(self, "review"))


class Attendance(models.Model):
    revision = models.ForeignKey(
        TrainingRevision, on_delete=models.PROTECT, related_name="attendees"
    )
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    name = models.CharField(max_length=301)
    job_title = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["name", "person_id"]
        constraints = [
            models.UniqueConstraint(fields=["revision", "person"], name="training_attended_once"),
            models.CheckConstraint(condition=Q(name__regex=r"\S"), name="training_attendee_name"),
        ]


class Review(models.Model):
    revision = models.OneToOneField(TrainingRevision, on_delete=models.PROTECT)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reviewer_name = models.CharField(max_length=301)
    reviewed_at = models.DateTimeField(auto_now_add=True)
    note = models.TextField(max_length=2000)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(note__regex=r"\S", reviewer_name__regex=r"\S"),
                name="training_review_facts",
            )
        ]


# Register the competency, declaration and personnel models in this app alongside training sessions.
from .competence import models as competence_models  # noqa: E402, F401
from .declarations.models import (  # noqa: E402, F401
    DeclarationAssignment,
    DeclarationResponse,
    DeclarationReview,
)
from .personnel import models as personnel_models  # noqa: E402, F401
