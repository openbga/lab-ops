"""Equipment and the events recorded against each item."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower


class Kind(models.TextChoices):
    CALIBRATION = "calibration", "Calibration"
    MAINTENANCE = "maintenance", "Maintenance"


NUMBER_PATTERN = r"^EQ-[0-9]{6,}$"


class Asset(models.Model):
    tag = models.CharField(max_length=64)
    name = models.CharField(max_length=160)
    custodian = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    location = models.CharField(max_length=160, blank=True)
    manufacturer = models.CharField(max_length=160, blank=True)
    model = models.CharField(max_length=160, blank=True)
    serial_number = models.CharField(max_length=160, blank=True)
    calibration_due_on = models.DateField(null=True, blank=True)
    maintenance_due_on = models.DateField(null=True, blank=True)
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
        ordering = ["tag", "pk"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(Lower("tag"), name="equipment_tag_unique"),
            models.CheckConstraint(
                condition=Q(name__regex=r"\S", tag__regex=r"^\S(.*\S)?$")
                & ~Q(tag__iregex=NUMBER_PATTERN),
                name="equipment_identification",
            ),
            models.CheckConstraint(
                condition=Q(retired_at=None, retired_by=None, retirement_reason="")
                | Q(
                    retired_at__isnull=False,
                    retired_by__isnull=False,
                    retirement_reason__regex=r"\S",
                ),
                name="equipment_retirement",
            ),
        ]
        indexes = [
            models.Index(
                fields=["calibration_due_on"],
                condition=Q(retired_at=None),
                name="equipment_calibration_due",
            ),
            models.Index(
                fields=["maintenance_due_on"],
                condition=Q(retired_at=None),
                name="equipment_maintenance_due",
            ),
        ]

    @property
    def number(self):
        return f"EQ-{self.pk:06d}"

    def __str__(self):
        return f"{self.tag} · {self.name}"


class Event(models.Model):
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=16, choices=Kind)
    occurred_on = models.DateField()
    note = models.TextField(max_length=2000)
    next_due_on = models.DateField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(auto_now_add=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-occurred_on", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=Kind.values, note__regex=r"\S")
                & (Q(next_due_on=None) | Q(next_due_on__gt=F("occurred_on"))),
                name="equipment_event_details",
            ),
        ]
        indexes = [
            models.Index(fields=["asset", "kind", "id"], name="equipment_event_order"),
        ]
