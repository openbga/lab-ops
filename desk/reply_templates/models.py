"""Plain text snippets for the reply and internal note composers."""

import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Upper

from desk.models import EntryKind

KIND_CHOICES = [(kind.value, kind.label) for kind in (EntryKind.REPLY, EntryKind.NOTE)]
PLACEHOLDERS = ("{ticket_number}", "{client_name}", "{laboratory_name}")
_TOKEN = re.compile("|".join(map(re.escape, PLACEHOLDERS)))
DUPLICATE = "An active template for this audience and message type already has this name."


def validate_text(text):
    plain = _TOKEN.sub("", text)
    if "{" in plain or "}" in plain:
        raise ValidationError(
            "Use braces only for {ticket_number}, {client_name} or {laboratory_name}."
        )


def render_text(text, *, ticket_number, client_name, laboratory_name):
    """Substitute once, literally. Skip the template if any required value is missing."""
    values = {
        "{ticket_number}": ticket_number,
        "{client_name}": client_name,
        "{laboratory_name}": laboratory_name,
    }
    if any(token in text and not (value or "").strip() for token, value in values.items()):
        return None
    return _TOKEN.sub(lambda match: values[match[0]], text)


class ReplyTemplate(models.Model):
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=5, choices=KIND_CHOICES)
    text = models.TextField(max_length=5000, validators=[MaxLengthValidator(5000), validate_text])
    team = models.ForeignKey(
        "teams.Team", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=[EntryKind.REPLY, EntryKind.NOTE]),
                name="desk_reply_template_kind",
            ),
            models.UniqueConstraint(
                Upper("name"),
                F("kind"),
                F("team"),
                condition=Q(retired_at__isnull=True),
                nulls_distinct=False,
                name="desk_reply_template_name",
                violation_error_message=DUPLICATE,
            ),
        ]

    def __str__(self):
        return self.name
