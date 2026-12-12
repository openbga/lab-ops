"""A disclosure belongs to a ticket. Only a deliberate person association can be exported."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class Disclosure(models.Model):
    ticket = models.ForeignKey("desk.ServiceRequest", on_delete=models.PROTECT, related_name="+")
    # Keep the exact attachment. A replacement on the ticket (even with the same
    # key) must never silently associate the record with a different person.
    person = models.ForeignKey(
        "links.LinkAttachment", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    disclosed_on = models.DateField()
    recipient = models.CharField(max_length=200)
    address = models.CharField(max_length=500, blank=True)
    description = models.CharField(max_length=500)
    purpose = models.CharField(max_length=500, blank=True)
    request_reference = models.CharField(max_length=200, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    replaces = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="replacement", null=True, blank=True
    )
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(recipient="") & ~Q(description=""),
                name="privacy_disclosure_details",
            ),
            models.CheckConstraint(
                condition=~Q(purpose="", request_reference=""),
                name="privacy_disclosure_basis",
            ),
            models.CheckConstraint(
                condition=Q(replaces__isnull=True, reason="")
                | Q(replaces__isnull=False) & ~Q(reason=""),
                name="privacy_disclosure_reason",
            ),
        ]
