"""Internal records of service disruptions and continuity exercises."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class Kind(models.TextChoices):
    OUTAGE = "outage", "Outage"
    LIMITED = "limited", "Limited service"


class Disruption(models.Model):
    title = models.CharField(max_length=160)
    kind = models.CharField(max_length=16, choices=Kind)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    affected = models.TextField(max_length=2000)
    actions = models.TextField(max_length=2000)
    notice = models.ForeignKey(
        "client_notices.Notice",
        on_delete=models.PROTECT,
        related_name="disruptions",
        null=True,
        blank=True,
    )
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-started_at", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    kind__in=Kind.values,
                    title__regex=r"\S",
                    affected__regex=r"\S",
                    actions__regex=r"\S",
                ),
                name="continuity_disruption_details",
            ),
            models.CheckConstraint(
                condition=Q(ended_at=None) | Q(ended_at__gt=F("started_at")),
                name="continuity_disruption_times",
            ),
        ]
        indexes = [models.Index(fields=["started_at", "id"], name="continuity_disruption_order")]

    @property
    def number(self):
        return f"DIS-{self.pk:06d}"

    @property
    def status(self):
        return "Restored" if self.ended_at else "Ongoing"

    def __str__(self):
        return self.number


class Exercise(models.Model):
    occurred_on = models.DateField()
    scenario = models.TextField(max_length=1000)
    lessons = models.TextField(max_length=2000)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-occurred_on", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(scenario__regex=r"\S", lessons__regex=r"\S"),
                name="continuity_exercise_details",
            ),
        ]
        indexes = [models.Index(fields=["occurred_on", "id"], name="continuity_exercise_order")]

    @property
    def number(self):
        return f"EXR-{self.pk:06d}"

    def __str__(self):
        return self.number
