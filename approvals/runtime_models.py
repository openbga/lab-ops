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
    """Intake snapshot or one-off client request. The mutable Step is provenance only."""

    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="approval_slots"
    )
    step = models.ForeignKey("approvals.Step", null=True, on_delete=models.PROTECT)
    step_revision = models.PositiveIntegerField(null=True)
    key = models.SlugField(max_length=60)
    position = models.PositiveIntegerField()
    name = models.CharField(max_length=120)
    instructions = models.TextField()
    client_approval = models.BooleanField(default=False)
    require_signature = models.BooleanField(default=False, db_default=False)
    amount_field = models.ForeignKey(
        "request_forms.TemplateField", null=True, blank=True, on_delete=models.PROTECT
    )
    margin = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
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
            models.CheckConstraint(
                condition=~Q(client_approval=True, require_signature=True),
                name="approval_slot_staff_signature",
            ),
            models.CheckConstraint(
                condition=Q(
                    client_approval=True, team__isnull=True, version__isnull=True, people_ids=[]
                )
                | Q(client_approval=False, amount_field__isnull=True),
                name="approval_slot_client",
            ),
            models.CheckConstraint(
                condition=Q(margin__isnull=True) | Q(amount_field__isnull=False, margin__gte=0),
                name="approval_slot_margin",
            ),
            models.UniqueConstraint(fields=["ticket", "position"], name="approval_slot_position"),
            models.UniqueConstraint(fields=["ticket", "key"], name="approval_slot_key"),
            models.CheckConstraint(
                condition=Q(position__range=(1, 3), step__isnull=False, step_revision__isnull=False)
                | Q(
                    position__gt=3,
                    step__isnull=True,
                    step_revision__isnull=True,
                    client_approval=True,
                    amount_field__isnull=True,
                ),
                name="approval_slot_source",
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
    sign_off = models.OneToOneField(
        "core.SignOff", null=True, blank=True, on_delete=models.PROTECT, related_name="approval_end"
    )
    received_from = models.CharField(max_length=160, blank=True, default="")
    received_via = models.CharField(max_length=160, blank=True, default="")

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome__in=Outcome.values)
                & (Q(outcome=Outcome.APPROVED) | ~Q(reason="")),
                name="approval_outcome_reason",
            ),
            models.CheckConstraint(
                condition=Q(received_from="", received_via="")
                | (
                    ~Q(received_from="")
                    & ~Q(received_via="")
                    & ~Q(reason="")
                    & Q(outcome__in=[Outcome.APPROVED, Outcome.DECLINED])
                ),
                name="approval_external_evidence",
            ),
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
