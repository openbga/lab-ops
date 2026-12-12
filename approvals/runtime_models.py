"""A ticket's pinned plan, its evaluations and decisions, and the current pointer per slot."""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import Q


class Outcome(models.TextChoices):
    APPROVED = "approved", "Approved"
    CHANGES = "changes", "Approved with changes"
    DECLINED = "declined", "Declined"
    WITHDRAWN = "withdrawn", "Withdrawn"
    SUPERSEDED = "superseded", "Superseded"


HUMAN = (Outcome.APPROVED, Outcome.CHANGES, Outcome.DECLINED)


class State(models.TextChoices):
    WAITING = "waiting", "Waiting for a decision"
    QUEUED = "queued", "Not yet asked"
    SKIPPED = "skipped", "Not needed"
    APPROVED = "approved", "Approved"
    CHANGES = "changes", "Approved with changes"
    DECLINED = "declined", "Declined"
    WITHDRAWN = "withdrawn", "Withdrawn"
    STOPPED = "stopped", "Stopped"


class Slot(models.Model):
    """Intake snapshot. The mutable Step is provenance only, never read to resume work."""

    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="approval_slots"
    )
    step = models.ForeignKey("approvals.Step", on_delete=models.PROTECT)
    step_revision = models.PositiveIntegerField()
    key = models.SlugField(max_length=60)
    position = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=120)
    instructions = models.TextField()
    conditions = models.JSONField()
    people_ids = ArrayField(models.PositiveBigIntegerField())
    team = models.ForeignKey("teams.Team", null=True, on_delete=models.PROTECT)
    version = models.ForeignKey(
        "decision_tables.DecisionTableVersion", null=True, on_delete=models.PROTECT
    )
    target_hours = models.PositiveIntegerField(null=True)
    calendar = models.ForeignKey(
        "service_levels.BusinessCalendar", null=True, on_delete=models.PROTECT
    )
    reminder_hours = models.PositiveIntegerField(null=True)

    class Meta:
        ordering = ("position",)
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["ticket", "position"], name="approval_slot_position"),
            models.UniqueConstraint(fields=["ticket", "key"], name="approval_slot_key"),
            models.CheckConstraint(
                condition=Q(position__range=(1, 3)), name="approval_slot_up_to_three"
            ),
        ]


class Attempt(models.Model):
    """One evaluation or ask. Only a waiting ask has a clock and can receive a decision."""

    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="approval_attempts"
    )
    slot = models.ForeignKey(Slot, on_delete=models.PROTECT, related_name="attempts")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    ticket_revision = models.PositiveIntegerField()
    state = models.CharField(max_length=12, choices=State)
    asked_at = models.DateTimeField(null=True)
    due_at = models.DateTimeField(null=True)
    row = models.ForeignKey("decision_tables.DecisionTableRow", null=True, on_delete=models.PROTECT)
    people_ids = ArrayField(models.PositiveBigIntegerField())
    team = models.ForeignKey("teams.Team", null=True, on_delete=models.PROTECT)
    answer_ids = ArrayField(models.PositiveBigIntegerField())
    reason = models.TextField(blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(state=State.WAITING, asked_at__isnull=False)
                | Q(state__in=[State.QUEUED, State.SKIPPED], asked_at=None, due_at=None),
                name="approval_ask_clock",
            ),
        ]
        indexes = [
            GinIndex(fields=["people_ids"], name="approval_named_staff"),
            models.Index(fields=["due_at"], condition=Q(due_at__isnull=False), name="approval_due"),
        ]


class End(models.Model):
    """Append once. Answer IDs reference the filled form's typed rows at decision time."""

    attempt = models.OneToOneField(Attempt, on_delete=models.PROTECT, related_name="end")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    ticket_revision = models.PositiveIntegerField()
    outcome = models.CharField(max_length=12, choices=Outcome)
    reason = models.TextField(blank=True)
    answer_ids = ArrayField(models.PositiveBigIntegerField())

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome__in=Outcome.values)
                & (Q(outcome=Outcome.APPROVED) | ~Q(reason="")),
                name="approval_outcome_reason",
            )
        ]


class Current(models.Model):
    """Only this projection changes. The ticket lock serializes all writes to its slots."""

    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="approval_states"
    )
    slot = models.OneToOneField(Slot, on_delete=models.PROTECT, related_name="current")
    attempt = models.OneToOneField(Attempt, on_delete=models.PROTECT, related_name="current")
    state = models.CharField(max_length=12, choices=State)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["ticket"], condition=Q(state=State.WAITING), name="approval_one_wait"
            ),
            models.CheckConstraint(condition=Q(state__in=State.values), name="approval_state"),
        ]
