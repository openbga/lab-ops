"""Personal ticket subscriptions and the colleagues named on internal notes."""

from django.conf import settings
from django.db import models


class TicketFollow(models.Model):
    """One person's current choice. Every change advances the version, even a resubscription."""

    ticket = models.ForeignKey("desk.ServiceRequest", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="ticket_follows"
    )
    following = models.BooleanField()
    version = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["ticket", "user"], name="desk_follow_once"),
        ]


class NoteMention(models.Model):
    entry = models.ForeignKey(
        "desk.RequestEntry", on_delete=models.PROTECT, related_name="mentions"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["entry", "user"], name="desk_mention_once"),
        ]
