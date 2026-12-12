"""Laboratory-wide staff vocabulary and the current tags on each ticket."""

from django.conf import settings
from django.db import models
from django.db.models.functions import Trim, Upper

DUPLICATE = "A ticket tag already has this name, including retired tags."


class TicketTag(models.Model):
    name = models.CharField(max_length=80)
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(
                Upper(Trim("name")),
                name="desk_ticket_tag_name",
                violation_error_message=DUPLICATE,
            ),
        ]

    def __str__(self):
        return f"{self.name} (retired)" if self.retired_at else self.name


class TicketTagAssignment(models.Model):
    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="tag_assignments"
    )
    tag = models.ForeignKey(TicketTag, on_delete=models.PROTECT, related_name="assignments")
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["ticket", "tag"], name="desk_ticket_tag_once"),
        ]


def tags_for_ticket(ticket):
    """For a ticket already read in the ordinary staff scope, including retired tags."""
    return TicketTag.objects.filter(assignments__ticket=ticket)
