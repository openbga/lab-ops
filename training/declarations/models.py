"""A recurring staff declaration and its signed responses and reviews."""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower


class DeclarationAssignment(models.Model):
    person = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="declarations"
    )
    title = models.CharField(max_length=160)
    statement = models.TextField(max_length=4000)
    repeat_months = models.PositiveSmallIntegerField()
    first_due_on = models.DateField()
    next_due_on = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    stopped_at = models.DateTimeField(null=True, blank=True)
    stopped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    stop_reason = models.TextField(max_length=2000, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                "person",
                Lower("title"),
                condition=Q(stopped_at__isnull=True),
                name="declaration_active_title",
            ),
            models.CheckConstraint(
                condition=Q(
                    title__regex=r"\S", statement__regex=r"\S", repeat_months__range=(1, 1200)
                ),
                name="declaration_facts",
            ),
            models.CheckConstraint(
                condition=Q(stopped_at__isnull=True, stopped_by__isnull=True, stop_reason="")
                | Q(stopped_at__isnull=False, stopped_by__isnull=False, stop_reason__regex=r"\S"),
                name="declaration_stop",
            ),
        ]
        indexes = [
            models.Index(
                fields=["next_due_on"], condition=Q(stopped_at__isnull=True), name="declaration_due"
            ),
        ]

    @property
    def number(self):
        return f"DEC-{self.pk:06d}"


class DeclarationResponse(models.Model):
    assignment = models.ForeignKey(
        DeclarationAssignment, on_delete=models.PROTECT, related_name="responses"
    )
    sign_off = models.OneToOneField("core.SignOff", on_delete=models.PROTECT, related_name="+")
    signed_on = models.DateField()
    due_on = models.DateField()
    next_due_on = models.DateField()
    has_interest = models.BooleanField()
    disclosure = models.TextField(max_length=2000, blank=True)
    reason = models.TextField(max_length=2000, blank=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(has_interest=True, disclosure__regex=r"\S")
                | Q(has_interest=False, disclosure=""),
                name="declaration_disclosure",
            ),
            models.CheckConstraint(
                condition=Q(next_due_on__gt=F("signed_on")), name="declaration_next_date"
            ),
        ]


class DeclarationReview(models.Model):
    response = models.OneToOneField(
        DeclarationResponse, on_delete=models.PROTECT, related_name="review"
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reviewed_at = models.DateTimeField(auto_now_add=True)
    note = models.TextField(max_length=2000)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(note__regex=r"\S"), name="declaration_review_note"),
        ]
