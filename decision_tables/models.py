"""Published rule lookups. A rule names the stable table, a run names a version and row."""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField, DecimalRangeField
from django.contrib.postgres.indexes import GinIndex, GistIndex
from django.db import models
from django.db.models.functions import Upper

from taxonomy.choices import Priority


class DecisionTable(models.Model):
    class Purpose(models.TextChoices):
        ROUTING = "routing", "Ticket routing"
        APPROVERS = "approvers", "Approval steps"

    purpose = models.CharField(max_length=12, choices=Purpose, default=Purpose.ROUTING)
    template = models.ForeignKey(
        "request_forms.RequestTemplate", on_delete=models.PROTECT, null=True, blank=True
    )
    name = models.CharField(max_length=120)
    current_version = models.ForeignKey(
        "DecisionTableVersion", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(Upper("name"), name="decision_table_name"),
            models.CheckConstraint(
                condition=models.Q(purpose="routing", template__isnull=True)
                | models.Q(purpose="approvers", template__isnull=False),
                name="decision_table_purpose",
            ),
        ]

    def __str__(self):
        return self.name


class DecisionTableVersion(models.Model):
    table = models.ForeignKey(DecisionTable, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    columns = ArrayField(models.TextField())
    outputs = ArrayField(models.TextField())
    number_columns = ArrayField(models.TextField())
    row_count = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField()

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["table", "number"], name="decision_table_version"),
            models.CheckConstraint(condition=~models.Q(reason=""), name="decision_version_reason"),
        ]


class DecisionTableRow(models.Model):
    version = models.ForeignKey(DecisionTableVersion, on_delete=models.PROTECT, related_name="rows")
    # Number the CSV records, counting the header as record 1.
    number = models.PositiveIntegerField()
    cells = models.JSONField()
    team = models.ForeignKey("teams.Team", on_delete=models.PROTECT, null=True)
    priority = models.CharField(max_length=12, choices=Priority, blank=True)

    # Index a column-qualified token per discrete input and closed numeric intervals
    # (the most varied numeric column first). No table-specific schema or SQL.
    tokens = ArrayField(models.TextField())
    ranges = ArrayField(DecimalRangeField())

    @property
    def approver_ids(self):
        # Indexed lookups load all the named accounts in the same statement.
        if hasattr(self, "_approver_ids"):
            return self._approver_ids
        return list(self.recipients.order_by("user_id").values_list("user_id", flat=True))

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["version", "number"], name="decision_version_row"),
            models.CheckConstraint(condition=models.Q(number__gte=2), name="decision_row_number"),
            models.CheckConstraint(
                condition=models.Q(team__isnull=False)
                | models.Q(priority__in=Priority.values)
                | (models.Q(cells__has_key="approvers") & ~models.Q(cells__approvers="")),
                name="decision_row_result",
            ),
        ]
        indexes = [
            GinIndex(fields=["tokens"], fastupdate=False, name="decision_row_tokens"),
            GistIndex(models.F("ranges__0"), name="decision_row_range"),
        ]


class DecisionTableRecipient(models.Model):
    """One named account on a published approval row. Membership of teams stays live."""

    row = models.ForeignKey(DecisionTableRow, on_delete=models.PROTECT, related_name="recipients")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["row", "user"], name="decision_row_recipient"),
        ]
