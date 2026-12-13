"""Snapshots of the supplied totals on one immutable fulfilment decision."""

from django.db import models


class FulfilmentLine(models.Model):
    class Action(models.TextChoices):
        SUPPLY = "supply", "Supply items"
        CORRECT = "correct", "Correct supplied totals"
        REVIEW = "review", "Confirm supplied totals"
        STATUS = "status", "Change status"

    change = models.ForeignKey(
        "desk.FulfilmentChange", on_delete=models.PROTECT, related_name="lines"
    )
    # The immutable answer retains the order quantity, label and exact unit in use that day.
    answer = models.ForeignKey(
        "request_forms.FieldValue", on_delete=models.PROTECT, related_name="+"
    )
    item = models.ForeignKey(
        "request_forms.CatalogItem", on_delete=models.PROTECT, related_name="+"
    )
    action = models.CharField(max_length=8, choices=Action)
    previous = models.DecimalField(max_digits=4, decimal_places=0, null=True)
    supplied = models.DecimalField(max_digits=4, decimal_places=0)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["change", "answer", "item"], name="desk_fulfilment_item_once"
            ),
            models.CheckConstraint(
                condition=models.Q(supplied__gte=0, previous__gte=0)
                & models.Q(action__in=["supply", "correct", "review", "status"]),
                name="desk_fulfilment_line_valid",
            ),
        ]
