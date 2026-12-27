"""Internal supplies. Each lot balance comes from a sequence of attributed movements."""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _

DIGITS = 14
PLACES = 4
MAXIMUM = Decimal("9999999999.9999")


class Item(models.Model):
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory", on_delete=models.PROTECT, related_name="+"
    )
    code = models.CharField(max_length=64)
    name = models.CharField(max_length=160)
    unit = models.CharField(max_length=60)
    minimum = models.DecimalField(
        max_digits=DIGITS,
        decimal_places=PLACES,
        validators=[MinValueValidator(0)],
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ["code", "pk"]
        constraints = [
            models.UniqueConstraint("laboratory", Lower("code"), name="inventory_item_code"),
            models.CheckConstraint(
                condition=Q(
                    code__regex=r"^\S(.*\S)?$",
                    name__regex=r"\S",
                    unit__regex=r"\S",
                    minimum__gte=0,
                    minimum__lte=MAXIMUM,
                ),
                name="inventory_item_details",
            ),
        ]

    def __str__(self):
        return f"{self.code} · {self.name}"


class ItemEdit(models.Model):
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="edits")
    revision = models.PositiveIntegerField()
    previous_name = models.CharField(max_length=160)
    previous_minimum = models.DecimalField(
        max_digits=DIGITS, decimal_places=PLACES, null=True, blank=True
    )
    name = models.CharField(max_length=160)
    minimum = models.DecimalField(max_digits=DIGITS, decimal_places=PLACES, null=True, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=1000)

    class Meta:
        default_permissions = ()
        ordering = ["-revision", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["item", "revision"], name="inventory_edit_revision"),
            models.CheckConstraint(
                condition=Q(revision__gt=1, reason__regex=r"\S"),
                name="inventory_edit_details",
            ),
        ]


class Lot(models.Model):
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="lots")
    number = models.CharField(max_length=64)
    location = models.CharField(max_length=160)
    expires_on = models.DateField(null=True, blank=True)
    balance = models.DecimalField(
        max_digits=DIGITS, decimal_places=PLACES, validators=[MinValueValidator(0)]
    )
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ["expires_on", "number", "pk"]
        constraints = [
            models.UniqueConstraint("item", Lower("number"), name="inventory_lot_number"),
            models.CheckConstraint(
                condition=Q(
                    number__regex=r"^\S(.*\S)?$",
                    location__regex=r"\S",
                    balance__gte=0,
                    balance__lte=MAXIMUM,
                ),
                name="inventory_lot_details",
            ),
        ]

    def __str__(self):
        return self.number


class MovementKind(models.TextChoices):
    RECEIPT = "receipt", _("Receipt")
    ISSUE = "issue", _("Issue")
    RECOUNT = "recount", _("Recount")
    EDIT = "lot_edited", _("Lot edited")


class Movement(models.Model):
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="movements")
    revision = models.PositiveIntegerField()
    kind = models.CharField(max_length=12, choices=MovementKind)
    delta = models.DecimalField(max_digits=DIGITS, decimal_places=PLACES)
    balance = models.DecimalField(max_digits=DIGITS, decimal_places=PLACES)
    reason = models.CharField(max_length=1000, blank=True)
    previous_location = models.CharField(max_length=160, blank=True)
    previous_expires_on = models.DateField(null=True, blank=True)
    location = models.CharField(max_length=160, blank=True)
    expires_on = models.DateField(null=True, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        ordering = ["-recorded_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["lot", "revision"], name="inventory_movement_revision"),
            models.CheckConstraint(
                condition=Q(kind=MovementKind.RECEIPT, delta__gt=0)
                | Q(kind=MovementKind.ISSUE, delta__lt=0)
                | Q(kind=MovementKind.RECOUNT, reason__regex=r"\S")
                | Q(kind=MovementKind.EDIT, delta=0, reason__regex=r"\S"),
                name="inventory_movement_details",
            ),
            models.CheckConstraint(
                condition=Q(kind=MovementKind.EDIT)
                | Q(previous_location="", previous_expires_on=None, location="", expires_on=None),
                name="inventory_movement_edit_only",
            ),
        ]
