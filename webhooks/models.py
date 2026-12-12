"""Explicit subscriptions and the transactional webhook outbox."""

import uuid

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q
from django.utils import timezone

from nonconformance.models import CapaStatus, Status


class Event(models.TextChoices):
    OPENED = "ticket.opened", "Ticket opened"
    STATUS = "ticket.status_changed", "Ticket status changed"
    CLOSED = "ticket.closed", "Ticket closed"
    NC = "nonconformance.status_changed", "Nonconformance status changed"
    CAPA = "capa.status_changed", "CAPA status changed"


class State(models.TextChoices):
    WAITING = "waiting", "Waiting"
    SENT = "sent", "Sent"
    NOT_SENT = "not_sent", "Not sent"
    FAILED = "failed", "Failed"


class Error(models.TextChoices):
    CONFIGURATION = "configuration", "Configuration unavailable"
    UNAVAILABLE = "unavailable", "Receiver unavailable"
    RESPONSE = "response", "Receiver did not accept the notice"


class Subscription(models.Model):
    connection = models.ForeignKey(
        "inbound.Connection", on_delete=models.PROTECT, related_name="subscriptions"
    )
    destination = models.SlugField(max_length=40)
    url = models.URLField(max_length=500)
    events = ArrayField(models.CharField(max_length=32, choices=Event), default=list, blank=True)
    revision = models.PositiveIntegerField(default=1)
    changed_at = models.DateTimeField(default=timezone.now)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "destination"], name="webhook_subscription_unique"
            ),
            models.CheckConstraint(
                condition=Q(events__contained_by=Event.values, revision__gt=0),
                name="webhook_subscription_valid",
            ),
        ]


class Delivery(models.Model):
    """Only the delivery outcome and retry schedule can change after enqueueing."""

    subscription = models.ForeignKey(
        Subscription, on_delete=models.PROTECT, related_name="deliveries"
    )
    subscription_revision = models.PositiveIntegerField()
    event = models.CharField(max_length=32, choices=Event)
    event_id = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, null=True, related_name="+"
    )
    nonconformance = models.ForeignKey(
        "nonconformance.Nonconformance", on_delete=models.PROTECT, null=True, related_name="+"
    )
    capa = models.ForeignKey(
        "nonconformance.Capa", on_delete=models.PROTECT, null=True, related_name="+"
    )
    number = models.CharField(max_length=20)
    revision = models.PositiveIntegerField()
    status_code = models.CharField(max_length=30, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    state = models.CharField(max_length=10, choices=State, default=State.WAITING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    last_attempt_at = models.DateTimeField(null=True)
    last_error = models.CharField(max_length=16, choices=Error, blank=True)
    sent_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["next_attempt_at", "id"],
                condition=Q(state=State.WAITING),
                name="webhook_due",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "event", "ticket", "nonconformance", "capa", "revision"],
                nulls_distinct=False,
                name="webhook_event_unique",
            ),
            models.CheckConstraint(
                condition=Q(
                    event__in=[Event.OPENED, Event.STATUS, Event.CLOSED],
                    ticket__isnull=False,
                    nonconformance__isnull=True,
                    capa__isnull=True,
                    status_code="",
                )
                | Q(
                    event=Event.NC,
                    ticket__isnull=True,
                    nonconformance__isnull=False,
                    capa__isnull=True,
                    status_code__in=Status.values,
                )
                | Q(
                    event=Event.CAPA,
                    ticket__isnull=True,
                    nonconformance__isnull=True,
                    capa__isnull=False,
                    status_code__in=CapaStatus.values,
                ),
                name="webhook_event_target",
            ),
            models.CheckConstraint(
                condition=Q(state__in=State.values, last_error__in=["", *Error.values]),
                name="webhook_delivery_outcome",
            ),
        ]


class DeliveryAttempt(models.Model):
    delivery = models.ForeignKey(Delivery, on_delete=models.PROTECT, related_name="history")
    attempt = models.PositiveSmallIntegerField()
    attempted_at = models.DateTimeField(default=timezone.now)
    state = models.CharField(max_length=10, choices=State)
    error = models.CharField(max_length=16, choices=Error, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["delivery", "attempt"], name="webhook_attempt_unique"),
            models.CheckConstraint(
                condition=Q(attempt__gt=0)
                & (
                    Q(state=State.SENT, error="")
                    | Q(state__in=[State.WAITING, State.FAILED], error__in=Error.values)
                ),
                name="webhook_attempt_outcome",
            ),
        ]
