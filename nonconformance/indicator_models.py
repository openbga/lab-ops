"""Laboratory indicators. Only figures entered by hand are persisted."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Floor
from django.utils import timezone


class Measure(models.TextChoices):
    TICKETS = "tickets", "Tickets opened"
    RESPONSES = "responses", "First response targets met (%)"
    RESOLUTIONS = "resolutions", "Resolution targets met (%)"
    COMPLAINTS = "complaints", "Complaints opened"
    PROBLEMS = "problems", "Tickets with a problem reason"
    NONCONFORMANCES = "nonconformances", "Nonconformances raised"
    MANUAL = "manual", "Entered by hand"


class Direction(models.TextChoices):
    MINIMUM = "minimum", "At least"
    MAXIMUM = "maximum", "At most"


PERCENTAGES = (Measure.RESPONSES, Measure.RESOLUTIONS)


class Indicator(models.Model):
    name = models.CharField(max_length=160)
    definition = models.TextField(max_length=2000)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    starts_on = models.DateField()
    review_months = models.PositiveSmallIntegerField()
    measure = models.CharField(max_length=20, choices=Measure)
    problem_reason = models.ForeignKey(
        "desk.ProblemReason", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    direction = models.CharField(max_length=10, choices=Direction)
    target = models.DecimalField(max_digits=18, decimal_places=4)
    unit = models.CharField(max_length=40, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    name__regex=r"\S",
                    definition__regex=r"\S",
                    starts_on__day=1,
                    review_months__range=(1, 12),
                    direction__in=Direction.values,
                    measure__in=Measure.values,
                ),
                name="indicator_details",
            ),
            models.CheckConstraint(
                condition=Q(measure=Measure.PROBLEMS, problem_reason__isnull=False)
                | (~Q(measure=Measure.PROBLEMS) & Q(problem_reason__isnull=True)),
                name="indicator_problem_reason",
            ),
            models.CheckConstraint(
                condition=Q(measure=Measure.MANUAL, unit__regex=r"\S")
                | (~Q(measure=Measure.MANUAL) & Q(unit="")),
                name="indicator_unit",
            ),
            models.CheckConstraint(
                condition=Q(target__lt=10**14)
                & (
                    Q(measure=Measure.MANUAL)
                    | Q(measure__in=PERCENTAGES, target__range=(0, 100))
                    | (~Q(measure__in=PERCENTAGES) & Q(target__gte=0, target=Floor("target")))
                ),
                name="indicator_target",
            ),
        ]

    @property
    def number(self):
        return f"QI-{self.pk:06d}"

    def __str__(self):
        return self.number

    @property
    def ends_on(self):
        if self.retired_at is None:
            return None
        return timezone.localdate(self.retired_at, timezone.get_default_timezone()).replace(day=1)


class IndicatorValue(models.Model):
    indicator = models.ForeignKey(Indicator, on_delete=models.PROTECT, related_name="values")
    month = models.DateField()
    value = models.DecimalField(max_digits=18, decimal_places=4)
    note = models.TextField(max_length=2000)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["indicator", "month"], name="indicator_month_once"),
            models.CheckConstraint(
                condition=Q(month__day=1, note__regex=r"\S", value__lt=10**14),
                name="indicator_value_details",
            ),
        ]


class IndicatorReview(models.Model):
    indicator = models.ForeignKey(Indicator, on_delete=models.PROTECT, related_name="reviews")
    period_start = models.DateField()
    period_end = models.DateField()
    action = models.TextField(max_length=4000)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["indicator", "period_start"], name="indicator_period_once"
            ),
            models.CheckConstraint(
                condition=Q(
                    period_start__day=1,
                    period_end__day=1,
                    period_end__gte=F("period_start"),
                    action__regex=r"\S",
                ),
                name="indicator_review_details",
            ),
        ]
