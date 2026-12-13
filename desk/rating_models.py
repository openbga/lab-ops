"""The opt-in and the permanent record of each eligible resolution and its outcome."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class RatingSettings(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    enabled = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)

    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=Q(id=1), name="desk_one_rating_setting")]


class RatingInvitation(models.Model):
    """The ticket's resolution time survives a reopen, even if nobody rates the service."""

    resolution = models.OneToOneField(
        "desk.RequestEntry", primary_key=True, on_delete=models.PROTECT, related_name="+"
    )
    resolved_at = models.DateTimeField(db_index=True)
    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        default_permissions = ()


class Rating(models.TextChoices):
    SATISFIED = "satisfied", "Satisfied"
    NEUTRAL = "neutral", "Neutral"
    DISSATISFIED = "dissatisfied", "Dissatisfied"


class RatingDecision(models.Model):
    """An explicit skip closes the invitation without recording a rating."""

    invitation = models.OneToOneField(
        RatingInvitation, primary_key=True, on_delete=models.PROTECT, related_name="decision"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    rating = models.CharField(max_length=12, choices=Rating.choices, null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(rating__in=Rating.values) | Q(rating=None), name="desk_valid_rating"
            )
        ]
