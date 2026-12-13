"""Immutable stock observations for catalog items at a performing laboratory."""

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

STOCK_DIGITS = 14
STOCK_PLACES = 4


class SupplyStockCount(models.Model):
    item = models.ForeignKey("request_forms.CatalogItem", on_delete=models.PROTECT)
    laboratory = models.ForeignKey("locations.PerformingLaboratory", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    counted_on = models.DateField()
    recorded_at = models.DateTimeField(auto_now_add=True)
    quantity = models.DecimalField(
        max_digits=STOCK_DIGITS, decimal_places=STOCK_PLACES, validators=[MinValueValidator(0)]
    )
    minimum = models.DecimalField(
        max_digits=STOCK_DIGITS,
        decimal_places=STOCK_PLACES,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    unit = models.CharField(max_length=60, blank=True)
    corrects = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="correction"
    )
    reason = models.TextField(blank=True)

    class Meta:
        default_permissions = ()
        indexes = [models.Index(fields=["laboratory", "item", "-id"], name="supply_stock_latest")]
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gte=0, minimum__gte=0), name="supply_stock_nonnegative"
            ),
            models.CheckConstraint(
                condition=Q(corrects__isnull=True, reason="")
                | (Q(corrects__isnull=False) & ~Q(reason="")),
                name="supply_stock_correction_reason",
            ),
        ]

    @property
    def low(self):
        return self.minimum is not None and self.quantity <= self.minimum
