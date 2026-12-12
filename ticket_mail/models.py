"""Deployment-bound contact delivery and an append-only queue for uncertain messages."""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class Mailbox(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    enabled = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)
    polling_mailbox = models.CharField(max_length=64, blank=True, default="", db_default="")
    actor = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    category = models.ForeignKey(
        "taxonomy.RequestCategory", on_delete=models.PROTECT, null=True, related_name="+"
    )
    text_categories = models.ManyToManyField("taxonomy.RequestCategory", related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(pk=1), name="mailbox_singleton"),
            models.CheckConstraint(
                condition=Q(enabled=False) | Q(actor__isnull=False, category__isnull=False),
                name="enabled_mailbox_has_actor_and_category",
            ),
        ]


class Delivery(models.Model):
    """A reference to one reply. Only the outbox owns mutable send state."""

    entry = models.OneToOneField("desk.RequestEntry", on_delete=models.PROTECT, related_name="+")
    contact = models.ForeignKey("clients.ClientContact", on_delete=models.PROTECT, related_name="+")
    contact_revision = models.PositiveIntegerField()
    address_digest = models.CharField(max_length=64)
    message_id = models.CharField(max_length=255, unique=True)
    reference = models.UUIDField(default=uuid.uuid4, unique=True)
    notice = models.OneToOneField("jobs.Notice", on_delete=models.PROTECT, related_name="+")


class Receipt(models.Model):
    class Outcome(models.TextChoices):
        DELIVERED = "delivered", "Delivered"
        HELD = "held", "Held"
        IGNORED = "ignored", "Ignored"

    fingerprint = models.CharField(max_length=64, unique=True)
    received_at = models.DateTimeField(auto_now_add=True)
    outcome = models.CharField(max_length=10, choices=Outcome)
    reason = models.CharField(max_length=60, blank=True)
    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="+", null=True
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome="delivered", ticket__isnull=False)
                | Q(outcome__in=["held", "ignored"], ticket__isnull=True),
                name="mail_receipt_ticket",
            )
        ]


class PollingPosition(models.Model):
    """A scheduling hint per mailbox. Only MailboxItem determines whether mail was consumed."""

    mailbox_key = models.CharField(max_length=64, primary_key=True)
    after_key = models.CharField(max_length=64)


class MailboxItem(models.Model):
    """One consumed POP3 item. Several copies of a message can share one receipt."""

    key = models.CharField(max_length=64, unique=True)
    receipt = models.ForeignKey(Receipt, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)


class HeldMessage(models.Model):
    """Keep the original destination so a later reassignment cannot redirect a release."""

    receipt = models.OneToOneField(Receipt, on_delete=models.PROTECT)
    sender = models.CharField(max_length=320, blank=True)
    subject = models.CharField(max_length=998, blank=True)
    body = models.TextField(blank=True)
    verified = models.BooleanField()
    thread_reference = models.UUIDField(null=True)
    can_release = models.BooleanField(default=False)
    contact = models.ForeignKey(
        "clients.ClientContact", on_delete=models.PROTECT, related_name="+", null=True
    )
    contact_revision = models.PositiveIntegerField(null=True)
    site = models.ForeignKey(
        "clients.ClientSite", on_delete=models.PROTECT, related_name="+", null=True
    )
    category = models.ForeignKey(
        "taxonomy.RequestCategory", on_delete=models.PROTECT, related_name="+", null=True
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(can_release=False)
                | (
                    Q(contact__isnull=False, contact_revision__isnull=False)
                    & (Q(thread_reference__isnull=False) | Q(category__isnull=False))
                ),
                name="held_mail_has_destination",
            )
        ]


class HeldFile(models.Model):
    message = models.ForeignKey(HeldMessage, on_delete=models.PROTECT, related_name="files")
    name = models.CharField(max_length=255)
    content = models.BinaryField()


class Review(models.Model):
    message = models.OneToOneField(HeldMessage, on_delete=models.PROTECT, related_name="review")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField()
    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="+", null=True
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(reason=""), name="mail_review_explanation")
        ]
