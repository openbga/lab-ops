"""A standing pickup and the permanent records of each scheduled visit."""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class _Record(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        abstract = True


class Schedule(_Record):
    site = models.ForeignKey(
        "clients.ClientSite", on_delete=models.PROTECT, related_name="pickup_schedules"
    )
    category = models.ForeignKey(
        "taxonomy.RequestCategory", on_delete=models.PROTECT, related_name="+"
    )
    weekdays = ArrayField(models.SmallIntegerField())
    first_on = models.DateField()
    last_on = models.DateField(null=True, blank=True)
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    time_zone = models.CharField(max_length=100)
    reason = models.CharField(max_length=2000)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    weekdays__len__range=(1, 7),
                    weekdays__contained_by=list(range(7)),
                    ends_at__gt=F("starts_at"),
                    time_zone__regex=r"\S",
                    reason__regex=r"\S",
                )
                & (Q(last_on=None) | Q(last_on__gte=F("first_on"))),
                name="pickups_schedule_valid",
            ),
        ]


class Stop(_Record):
    schedule = models.OneToOneField(Schedule, on_delete=models.PROTECT, related_name="stop")
    reason = models.CharField(max_length=2000)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(reason__regex=r"\S"), name="pickups_stop_reason"),
        ]


class Occurrence(_Record):
    schedule = models.ForeignKey(Schedule, on_delete=models.PROTECT, related_name="occurrences")
    service_date = models.DateField()
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(db_index=True)
    ticket = models.OneToOneField(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="pickup_occurrence"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("schedule", "service_date"), name="pickups_service_date"
            ),
            models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")), name="pickups_window"),
        ]


class PickupStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    COLLECTED = "collected", "Collected"
    CANCELLED = "cancelled", "Cancelled"


class Outcome(_Record):
    occurrence = models.ForeignKey(Occurrence, on_delete=models.PROTECT, related_name="outcomes")
    revision = models.PositiveIntegerField()
    status = models.CharField(max_length=12, choices=PickupStatus.choices)
    reason = models.CharField(max_length=2000)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("occurrence", "revision"), name="pickups_outcome_revision"
            ),
            models.CheckConstraint(
                condition=Q(revision__gt=0, status__in=PickupStatus.values, reason__regex=r"\S"),
                name="pickups_outcome_valid",
            ),
        ]


class Escalation(_Record):
    occurrence = models.OneToOneField(
        Occurrence, on_delete=models.PROTECT, related_name="escalation"
    )
    recipient_count = models.PositiveIntegerField()
