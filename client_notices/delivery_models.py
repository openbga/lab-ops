"""Permanent handoff to the email outbox. The outbox owns attempts and their outcome."""

from django.db import models


class Delivery(models.Model):
    recipient = models.OneToOneField("Recipient", on_delete=models.PROTECT)
    message = models.OneToOneField("jobs.Notice", on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
