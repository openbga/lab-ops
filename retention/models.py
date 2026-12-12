"""Each decision appends one revision. Earlier periods and released holds stay intact."""

from django.conf import settings
from django.db import models
from django.db.models import Q

MAX_PERIODS = {"days": 36525, "months": 1200, "years": 100}


class Decision(models.Model):
    revision = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    occurred_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=2000)

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=Q(revision__gt=0, reason__regex=r"\S"), name="retention_%(class)s_valid"
            )
        ]


class ReviewPeriod(Decision):
    category = models.CharField(max_length=16)
    amount = models.PositiveIntegerField(null=True, blank=True)
    unit = models.CharField(max_length=6, blank=True)

    class Meta:
        constraints = [
            *Decision.Meta.constraints,
            models.UniqueConstraint(
                fields=("category", "revision"), name="retention_period_revision"
            ),
            models.CheckConstraint(
                condition=Q(amount=None, unit="")
                | (
                    Q(amount__isnull=False)
                    & (
                        Q(unit="days", amount__range=(1, MAX_PERIODS["days"]))
                        | Q(unit="months", amount__range=(1, MAX_PERIODS["months"]))
                        | Q(unit="years", amount__range=(1, MAX_PERIODS["years"]))
                    )
                ),
                name="retention_period_duration",
            ),
        ]

    def __str__(self):
        if self.amount is None:
            return "Not set"
        unit = self.unit.removesuffix("s") if self.amount == 1 else self.unit
        return f"{self.amount} {unit}"


class HoldChange(Decision):
    source = models.SlugField(max_length=60, db_index=False)
    record_id = models.CharField(max_length=36)
    held = models.BooleanField()

    class Meta:
        constraints = [
            *Decision.Meta.constraints,
            models.UniqueConstraint(
                fields=("source", "record_id", "revision"), name="retention_hold_revision"
            ),
        ]
