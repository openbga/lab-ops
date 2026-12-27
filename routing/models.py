"""A mutable ordering of immutable rule revisions. Runs contain only references and codes."""

from django.conf import settings
from django.db import models
from django.db.models import Q

from taxonomy.choices import Priority


class Event(models.TextChoices):
    CREATED = "created", "Ticket raised"
    ASSIGNED = "assigned", "Assignment changed"
    STATUS = "status", "Status changed"
    PRIORITY = "priority", "Priority changed"
    CATEGORY = "category", "Category changed"
    CLIENT_REPLY = "client_reply", "Client replied"
    ANSWER = "answer", "Form answer corrected"
    APPROVAL = "approval", "Approval decision recorded"
    TARGET = "target", "Service target passed"
    ELAPSED = "elapsed", "Time in state passed"


class Operation(models.TextChoices):
    CREATED = "created", "Added"
    CHANGED = "changed", "Changed"
    MOVED = "moved", "Moved"
    RETIRED = "retired", "Retired"


class Outcome(models.TextChoices):
    APPLIED = "applied", "Applied"
    UNMATCHED = "unmatched", "Conditions did not match"
    INACTIVE = "inactive", "Team inactive"
    NO_ROW = "no_row", "No matching table row"
    REVIEW = "review", "A laboratory transfer needs review"
    KEPT = "kept", "Kept the team chosen by staff"
    CLOSED = "closed", "Ticket closed"


class Rule(models.Model):
    # A new rule first gets its stable identifier. A deferred constraint then requires
    # the first revision in the same commit. Later publications advance the pointer.
    current = models.ForeignKey(
        "RuleRevision", null=True, on_delete=models.PROTECT, related_name="+"
    )
    position = models.PositiveIntegerField()
    retired = models.BooleanField(default=False)
    # The two lists share the interpreter and immutable history. Placement is ordered
    # by specificity. All other actions follow in the order the administrator chose.
    placement = models.BooleanField(default=False)

    class Meta:
        ordering = ["position", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(position=0, retired=True) | Q(position__gt=0, retired=False),
                name="routing_rule_live_position",
            ),
        ]

    def __str__(self):
        return self.current.name if self.current_id else "New ticket rule"


class RuleRevision(models.Model):
    rule = models.ForeignKey(Rule, on_delete=models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    name = models.CharField(max_length=120)
    event = models.CharField(max_length=16, choices=Event)
    # Empty for a single unfiltered event. Otherwise event and timer mirror the first row.
    triggers = models.JSONField(default=list)
    conditions = models.JSONField()
    team = models.ForeignKey("teams.Team", null=True, on_delete=models.PROTECT)
    priority = models.CharField(max_length=12, choices=Priority, blank=True)
    table = models.ForeignKey("decision_tables.DecisionTable", null=True, on_delete=models.PROTECT)
    stop = models.BooleanField(default=False)
    note = models.TextField(blank=True)
    notify = models.JSONField(default=list)
    timer = models.JSONField(default=dict)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    position = models.PositiveIntegerField()
    operation = models.CharField(max_length=12, choices=Operation)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["rule", "number"], name="routing_revision_number"),
            models.CheckConstraint(condition=Q(number__gt=0), name="routing_positive_revision"),
            models.CheckConstraint(
                condition=~Q(reason="") & ~Q(name=""), name="routing_attribution"
            ),
            models.CheckConstraint(condition=Q(event__in=Event.values), name="routing_known_event"),
            models.CheckConstraint(
                condition=Q(operation__in=Operation.values), name="routing_known_operation"
            ),
            models.CheckConstraint(
                condition=Q(table__isnull=True) | Q(team__isnull=True, priority=""),
                name="routing_one_destination",
            ),
            models.CheckConstraint(
                condition=Q(note="")
                | (~Q(event=Event.CREATED) & ~Q(triggers__contains=[{"event": Event.CREATED}])),
                name="routing_intake_actions",
            ),
            models.CheckConstraint(
                condition=Q(priority="") | Q(priority__in=Priority.values),
                name="routing_known_priority",
            ),
        ]

    def __str__(self):
        return f"{self.name} (revision {self.number})"


class RuleRun(models.Model):
    """One considered rule, including when it had no effect. Never store its inputs."""

    request = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="rule_runs"
    )
    rule = models.ForeignKey(Rule, on_delete=models.PROTECT, related_name="runs")
    revision = models.ForeignKey(RuleRevision, on_delete=models.PROTECT, related_name="runs")
    event = models.CharField(max_length=16, choices=Event)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    matched = models.BooleanField()
    outcome = models.CharField(max_length=16, choices=Outcome)
    team = models.ForeignKey("teams.Team", null=True, on_delete=models.PROTECT)
    priority = models.CharField(max_length=12, choices=Priority, blank=True)
    table_version = models.ForeignKey(
        "decision_tables.DecisionTableVersion", null=True, on_delete=models.PROTECT
    )
    table_row = models.ForeignKey(
        "decision_tables.DecisionTableRow", null=True, on_delete=models.PROTECT
    )
    noted = models.BooleanField(default=False)
    notified = models.PositiveIntegerField(default=0)
    # Scheduled occurrences are keyed by the service clock or the entry into this state.
    occurrence = models.CharField(max_length=128, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["rule", "-created_at", "-id"], name="routing_runs_latest"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["rule", "request", "occurrence"],
                condition=~Q(occurrence=""),
                name="routing_one_run_per_occurrence",
            ),
            models.CheckConstraint(
                condition=Q(outcome__in=Outcome.values), name="routing_known_outcome"
            ),
            models.CheckConstraint(
                condition=Q(team__isnull=True, priority="", noted=False, notified=0)
                | Q(matched=True, outcome=Outcome.APPLIED),
                name="routing_actions_only_on_match",
            ),
        ]
