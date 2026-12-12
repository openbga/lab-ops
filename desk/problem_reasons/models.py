"""Staff problem reasons, each belonging to one ticket category."""

from django.conf import settings
from django.db import models
from django.db.models.functions import Trim, Upper

CATEGORY_KEYS = ("sample-problem", "requisition-information")
DUPLICATE = "This category already has a problem reason with this name, including retired reasons."


class ProblemReason(models.Model):
    category = models.ForeignKey(
        "taxonomy.RequestCategory", on_delete=models.PROTECT, related_name="problem_reasons"
    )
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
                "category",
                Upper(Trim("name")),
                name="desk_problem_reason_name",
                violation_error_message=DUPLICATE,
            ),
        ]

    def __str__(self):
        return f"{self.name} (retired)" if self.retired_at else self.name
