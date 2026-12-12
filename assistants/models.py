"""Approved assistants, their narrow grants and content-free history for this deployment."""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.request_logging import current_request_id


class Group(models.TextChoices):
    TICKETS = "tickets", "Tickets"
    CLIENTS = "clients", "Client organizations"
    NONCONFORMANCE = "nonconformance", "Nonconformances and CAPAs"
    DOCUMENTS = "documents", "Controlled documents"
    AUDITS = "internal_audits", "Internal audits"


class DeskAction(models.TextChoices):
    NOTE = "add_internal_note", "Add an internal note"
    TAKE = "take_ticket", "Take a ticket"
    REPLY = "portal_reply", "Reply to a ticket you raised"
    LOG = "log_ticket", "Log a ticket"
    RAISE = "portal_raise_ticket", "Raise a ticket from the service menu"


class Disclosure(models.TextChoices):
    FACTS = "facts", "Record facts"
    TEXT = "text", "Text people wrote"
    LINKS = "links", "Links to external records"
    CONTACTS = "contacts", "Contact details"
    PATIENT = "patient", "One patient value"


OPTIONAL_CLASSES = (Disclosure.TEXT, Disclosure.LINKS, Disclosure.CONTACTS)


def _codes():
    return ArrayField(models.CharField(max_length=80), default=list, blank=True)


class Policy(models.Model):
    """The absent row has the same effect as a policy that has never been enabled."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    is_enabled = models.BooleanField(default=False)
    roles = _codes()
    allow_portal = models.BooleanField(default=False)
    metadata_hosts = ArrayField(models.CharField(max_length=253), default=list, blank=True)
    lifetime_days = models.PositiveSmallIntegerField(default=30)
    idle_days = models.PositiveSmallIntegerField(default=7)
    calls_per_minute = models.PositiveIntegerField(default=60)
    groups = _codes()
    actions = ArrayField(models.CharField(max_length=80), default=list, db_default=[], blank=True)
    classes = _codes()
    revision = models.PositiveIntegerField(default=0)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(pk=1), name="assistant_single_policy"),
            models.CheckConstraint(
                condition=Q(
                    lifetime_days__range=(1, 90), idle_days__range=(1, 30), calls_per_minute__gt=0
                ),
                name="assistant_positive_limits",
            ),
        ]


class Client(models.Model):
    """One manual registration. Public metadata hosts convey no patient authority."""

    client_id = models.CharField(max_length=512, unique=True)
    name = models.CharField(max_length=120)
    redirect_uris = ArrayField(models.CharField(max_length=2048), default=list)
    is_active = models.BooleanField(default=True)
    allow_patient = models.BooleanField(default=False)
    agreement = models.TextField(blank=True)
    agreed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    agreed_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        ordering = ("name", "pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(allow_patient=False)
                | (
                    Q(is_active=True, agreed_by__isnull=False, agreed_at__isnull=False)
                    & ~Q(agreement="")
                ),
                name="assistant_patient_agreement",
            )
        ]


class Connection(models.Model):
    """The signed-in person's approval. The allowed tool names and classes never grow."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    client_id = models.CharField(max_length=512)
    client_name = models.CharField(max_length=120)
    registration = models.ForeignKey(Client, on_delete=models.PROTECT, null=True, related_name="+")
    redirect_uri = models.CharField(max_length=2048)
    resource = models.CharField(max_length=512)
    tools = _codes()
    classes = _codes()
    patient = models.BooleanField(default=False)
    approved_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    last_used_at = models.DateTimeField(null=True)
    window_start = models.DateTimeField(null=True)
    calls = models.PositiveIntegerField(default=0)
    ended_at = models.DateTimeField(null=True)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    end_reason = models.TextField(blank=True)

    class Meta:
        default_permissions = ()
        ordering = ("-approved_at", "-pk")
        indexes = [
            models.Index(fields=["user", "-approved_at"], name="assistant_owner_connections"),
            models.Index(
                fields=["client_id"], condition=Q(ended_at=None), name="assistant_live_clients"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(expires_at__gt=models.F("approved_at")),
                name="assistant_connection_expires",
            ),
            models.CheckConstraint(
                condition=Q(patient=False) | Q(registration__isnull=False),
                name="assistant_named_patient_grant",
            ),
        ]


class ActionReceipt(models.Model):
    """One committed change per connection and key, without storing the key or input."""

    connection = models.ForeignKey(Connection, on_delete=models.PROTECT, related_name="+")
    operation = models.CharField(max_length=80, choices=DeskAction)
    key_digest = models.CharField(max_length=64)
    request_digest = models.CharField(max_length=64)
    ticket = models.ForeignKey("desk.ServiceRequest", on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()
    entry = models.OneToOneField(
        "desk.RequestEntry", on_delete=models.PROTECT, related_name="assistant_action"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "key_digest"], name="assistant_action_key"
            ),
        ]


class Credential(models.Model):
    class Kind(models.TextChoices):
        CODE = "code", "Authorization code"
        ACCESS = "access", "Access token"
        REFRESH = "refresh", "Refresh token"

    connection = models.ForeignKey(Connection, on_delete=models.PROTECT, related_name="credentials")
    digest = models.CharField(max_length=64, unique=True)
    kind = models.CharField(max_length=10, choices=Kind)
    challenge = models.CharField(max_length=43, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(kind="code") & ~Q(challenge="")
                | Q(kind__in=["access", "refresh"], challenge=""),
                name="assistant_code_has_challenge",
            ),
        ]


class Activity(models.Model):
    class Action(models.TextChoices):
        APPROVAL = "approval", "Connection approved"
        REFUSAL = "refusal", "Connection refused"
        TOKEN = "token", "Authorization exchanged"
        REFRESH = "refresh", "Connection renewed"
        ENDED = "ended", "Connection ended"
        CALL = "call", "Assistant request"

    class Outcome(models.TextChoices):
        ALLOWED = "allowed", "Allowed"
        DENIED = "denied", "Refused"
        INVALID = "invalid", "Invalid request"
        NOT_FOUND = "not_found", "Not found"
        LIMITED = "limited", "Rate limited"

    occurred_at = models.DateTimeField(default=timezone.now)
    request_ref = models.CharField(max_length=32, blank=True, default=current_request_id)
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    connection = models.ForeignKey(
        Connection, null=True, on_delete=models.PROTECT, related_name="+"
    )
    client_name = models.CharField(max_length=120, blank=True)
    action = models.CharField(max_length=12, choices=Action)
    outcome = models.CharField(max_length=12, choices=Outcome)
    operation = models.CharField(max_length=80, blank=True)
    object_type = models.CharField(max_length=100, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    row_count = models.PositiveSmallIntegerField(null=True)
    classes = _codes()

    class Meta:
        default_permissions = ()
        ordering = ("-occurred_at", "-pk")
        indexes = [
            models.Index(fields=["-occurred_at", "-id"], name="assistant_activity_latest"),
            models.Index(fields=["account", "-occurred_at"], name="assistant_activity_person"),
        ]
