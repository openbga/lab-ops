"""Staff work on a ticket and the laboratory's rule for resolving it."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

DAY_MINUTES = 1440


class TimeEntry(models.Model):
    """The latest row in each chain counts. Zero on a correction cancels the work."""

    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="time_entries"
    )
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    worked_on = models.DateField()
    minutes = models.PositiveSmallIntegerField()
    work_note = models.TextField(blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)
    entry = models.ForeignKey(
        "desk.RequestEntry", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    replaces = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="correction"
    )
    reason = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(minutes__lte=DAY_MINUTES), name="time_entry_day_limit"
            ),
            models.CheckConstraint(
                condition=Q(replaces=None, reason="", person=F("actor"), minutes__gt=0)
                | Q(replaces__isnull=False, reason__regex=r"\S"),
                name="time_entry_correction",
            ),
            models.UniqueConstraint(
                fields=["entry"],
                condition=Q(replaces=None, entry__isnull=False),
                name="time_entry_one_per_message",
            ),
        ]


class TimePolicy(models.Model):
    class Mode(models.TextChoices):
        OFF = "off", "Off"
        ALL = "all", "All categories"
        SELECTED = "selected", "Selected categories"

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    mode = models.CharField(max_length=8, choices=Mode, default=Mode.OFF)
    categories = models.ManyToManyField("taxonomy.RequestCategory", blank=True, related_name="+")
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(id=1, mode__in=["off", "all", "selected"]), name="single_time_policy"
            ),
        ]
