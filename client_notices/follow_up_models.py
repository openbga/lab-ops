"""A follow-up remains attached even after acknowledgement, withdrawal or ticket closure."""

from django.conf import settings
from django.db import models
from django.utils import timezone


class FollowUp(models.Model):
    recipient = models.OneToOneField(
        "client_notices.Recipient", on_delete=models.PROTECT, related_name="follow_up"
    )
    ticket = models.OneToOneField("desk.ServiceRequest", on_delete=models.PROTECT, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        default_permissions = ()
