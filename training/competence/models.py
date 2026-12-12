"""A permanent person and subject identify each independent history."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower, Trim

from documents.services import add_months

MAX_ELEMENTS = 50


class Outcome(models.TextChoices):
    PASS = "pass", "Pass"
    FURTHER_WORK = "further_work", "Further work needed"


class Recorded(models.Model):
    """The recorder may differ from the person who made the decision."""

    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_name = models.CharField(max_length=301)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class AssessmentRecord(models.Model):
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    area = models.CharField(max_length=200)

    class Meta:
        constraints = [
            models.UniqueConstraint("person", Lower(Trim("area")), name="training_person_area"),
            models.CheckConstraint(condition=Q(area__regex=r"^\S(.*\S)?$"), name="training_area"),
        ]


class Assessment(Recorded):
    record = models.ForeignKey(AssessmentRecord, on_delete=models.PROTECT, related_name="entries")
    number = models.PositiveIntegerField()
    name = models.CharField(max_length=301)
    assessed_on = models.DateField()
    assessor = models.CharField(max_length=300)
    assessor_role = models.CharField(max_length=150)
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    repeat_months = models.PositiveSmallIntegerField()
    element_count = models.PositiveSmallIntegerField()
    note = models.TextField(max_length=2000, blank=True)
    reason = models.TextField(max_length=2000, blank=True)
    voided = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["record", "number"], name="training_assessment_once"),
            models.CheckConstraint(
                condition=Q(
                    name__regex=r"\S",
                    assessor__regex=r"\S",
                    assessor_role__regex=r"\S",
                    recorded_name__regex=r"\S",
                    outcome__in=Outcome.values,
                    repeat_months__range=(1, 1200),
                    element_count__range=(1, MAX_ELEMENTS),
                ),
                name="training_assessment_facts",
            ),
            models.CheckConstraint(
                condition=Q(voided=False, reason="") | Q(number__gt=1, reason__regex=r"\S"),
                name="training_assessment_reason",
            ),
        ]

    @property
    def next_on(self):
        return None if self.voided else add_months(self.assessed_on, self.repeat_months)

    @property
    def revision(self):
        return self.number


class AssessmentElement(models.Model):
    assessment = models.ForeignKey(Assessment, on_delete=models.PROTECT, related_name="elements")
    name = models.CharField(max_length=200)
    assessed_on = models.DateField()
    method = models.CharField(max_length=150)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                "assessment", Lower(Trim("name")), name="training_element_once"
            ),
            models.CheckConstraint(
                condition=Q(name__regex=r"^\S(.*\S)?$", method__regex=r"\S"),
                name="training_element_facts",
            ),
        ]


class AuthorizationRecord(models.Model):
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    task = models.CharField(max_length=200)

    class Meta:
        constraints = [
            models.UniqueConstraint("person", Lower(Trim("task")), name="training_person_task"),
            models.CheckConstraint(condition=Q(task__regex=r"^\S(.*\S)?$"), name="training_task"),
        ]


class Authorization(Recorded):
    record = models.ForeignKey(
        AuthorizationRecord, on_delete=models.PROTECT, related_name="entries"
    )
    number = models.PositiveIntegerField()
    name = models.CharField(max_length=301)
    authorizer = models.CharField(max_length=300)
    granted_on = models.DateField()
    note = models.TextField(max_length=2000, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["record", "number"], name="training_authorization_once"
            ),
            models.CheckConstraint(
                condition=Q(name__regex=r"\S", authorizer__regex=r"\S", recorded_name__regex=r"\S"),
                name="training_authorization_facts",
            ),
        ]

    @property
    def active(self):
        return not hasattr(self, "withdrawal")

    @property
    def revision(self):
        # Each grant and its optional withdrawal have distinct stale form tokens.
        return 2 * self.number - int(self.active)


class Withdrawal(Recorded):
    authorization = models.OneToOneField(Authorization, on_delete=models.PROTECT)
    withdrawn_by = models.CharField(max_length=300)
    withdrawn_on = models.DateField()
    reason = models.TextField(max_length=2000)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    withdrawn_by__regex=r"\S", reason__regex=r"\S", recorded_name__regex=r"\S"
                ),
                name="training_withdrawal_facts",
            ),
        ]
