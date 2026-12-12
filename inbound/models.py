"""One authorization policy per connected system. Calls never use browser credentials."""

import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from core.request_logging import current_request_id

MAX_LIFETIME = timedelta(days=366)


class Scope(models.TextChoices):
    NC_OPEN = "nc.open", "Open nonconformances"
    NC_READ = "nc.read", "Read nonconformances"
    NC_LINK = "nc.link", "Link nonconformances"
    LINKS = "links", "Find and link tickets"
    ORDERS = "orders", "Read supply orders and pickups"


class Connection(models.Model):
    system = models.OneToOneField(
        "links.ExternalSystem", on_delete=models.PROTECT, related_name="inbound_connection"
    )
    account = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="inbound_connection"
    )
    revision = models.PositiveIntegerField(default=1)
    allow_person_links = models.BooleanField(default=False)
    snapshot_keys = ArrayField(models.SlugField(max_length=40), blank=True, default=list)
    snapshot_days = models.PositiveSmallIntegerField(default=7)
    clients = models.ManyToManyField("clients.Client", blank=True, related_name="+")
    sites = models.ManyToManyField("clients.ClientSite", blank=True, related_name="+")
    categories = models.ManyToManyField("taxonomy.RequestCategory", blank=True, related_name="+")
    order_categories = models.ManyToManyField(
        "taxonomy.RequestCategory", blank=True, related_name="+"
    )
    order_fields = models.ManyToManyField(
        "request_forms.TemplateField", blank=True, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(snapshot_days__range=(1, 30)), name="inbound_snapshot_duration"
            ),
        ]


class Token(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    connection = models.ForeignKey(Connection, on_delete=models.PROTECT, related_name="tokens")
    digest = models.CharField(max_length=64, editable=False)
    scopes = ArrayField(models.CharField(max_length=16, choices=Scope))
    issued_at = models.DateTimeField(default=timezone.now)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    expires_at__gt=F("issued_at"), expires_at__lte=F("issued_at") + MAX_LIFETIME
                ),
                name="inbound_token_lifetime",
            ),
            models.CheckConstraint(
                condition=Q(scopes__len__gt=0, scopes__contained_by=Scope.values),
                name="inbound_token_scopes",
            ),
            models.CheckConstraint(
                condition=Q(revoked_at__isnull=True, revoked_by__isnull=True, reason="")
                | (Q(revoked_at__isnull=False, revoked_by__isnull=False) & ~Q(reason="")),
                name="inbound_token_revocation",
            ),
        ]

    @property
    def is_live(self):
        return self.revoked_at is None and self.expires_at > timezone.now()


class Window(models.Model):
    """One row per token, locked only by callers of that token."""

    token = models.OneToOneField(Token, on_delete=models.CASCADE, primary_key=True)
    minute = models.DateTimeField(null=True)
    calls = models.PositiveIntegerField(default=0)


class Activity(models.Model):
    """Append-only access history. Target IDs come from authorized domain objects only."""

    class Outcome(models.TextChoices):
        READ = "read", "Read"
        CHANGED = "changed", "Changed"
        REPLAYED = "replayed", "Replayed"
        REFUSED = "refused", "Refused"

    occurred_at = models.DateTimeField(auto_now_add=True)
    request_ref = models.CharField(
        max_length=32, default=current_request_id, blank=True, db_index=True
    )
    token = models.ForeignKey(Token, on_delete=models.PROTECT)
    scope = models.CharField(max_length=16, choices=Scope, blank=True)
    operation = models.CharField(max_length=80)
    outcome = models.CharField(max_length=10, choices=Outcome)
    status = models.PositiveSmallIntegerField()
    ticket_ids = ArrayField(models.BigIntegerField(), blank=True, default=list)
    nc_ids = ArrayField(models.BigIntegerField(), blank=True, default=list)
    idempotency_key = models.CharField(max_length=128, blank=True)

    class Meta:
        indexes = [models.Index(fields=["-occurred_at", "-id"], name="inbound_recent")]


class Receipt(models.Model):
    """Only the minimal acknowledgment of a successful change, retained across rotations."""

    connection = models.ForeignKey(Connection, on_delete=models.PROTECT)
    key = models.CharField(max_length=128)
    fingerprint = models.CharField(max_length=64)
    response = models.JSONField()
    activity = models.OneToOneField(Activity, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["connection", "key"], name="inbound_receipt_key")
        ]


class TicketSnapshot(models.Model):
    """Temporary fields of one attachment. A refresh replaces the preceding values."""

    attachment = models.OneToOneField(
        "links.LinkAttachment", primary_key=True, on_delete=models.CASCADE
    )
    received_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)
    values = models.JSONField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(expires_at__gt=F("received_at")),
                name="inbound_snapshot_lifetime",
            )
        ]
