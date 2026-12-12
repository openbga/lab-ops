"""Optional laboratory schedules for whole-scope access reviews, independent of signatures."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import DateField, ExpressionWrapper, F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from core.audit import record_event, snapshot
from region_access.scope import unrestricted_regions

from . import access_reviews, reviews
from .models import AccessReview, AccessReviewSchedule, AccessScope
from .permissions import require_reviewer

CHANGED = "access_review.schedule_changed"


def _signing_days(scope):
    # Numbers follow signing order. An organization review can never reset the all-portal date.
    return (
        AccessReview.objects.filter(scope=scope, organization_id=None)
        .order_by("-pk")
        .annotate(day=TruncDate("signed_at", tzinfo=timezone.get_default_timezone()))
        .values_list("day", flat=True)
    )


def scheduled_reviews(reader):
    """For an authorized reviewer, the same whole scopes as visible_reviews()."""
    last = Subquery(_signing_days(OuterRef("scope"))[:1])
    next_day = ExpressionWrapper(last + F("interval_days"), output_field=DateField())
    return AccessReviewSchedule.objects.filter(
        Q(scope=AccessScope.STAFF) | unrestricted_regions(reader),
        interval_days__isnull=False,
    ).annotate(due_on=Coalesce(next_day, "first_due"))


def _require_unrestricted(reader):
    if not access_reviews.all_organizations(reader):
        raise PermissionDenied("Changing access review schedules requires access to every region.")


def current_schedule(reader, scope):
    require_reviewer(reader)
    _require_unrestricted(reader)
    current = AccessReviewSchedule.objects.filter(pk=scope).first()
    return current or AccessReviewSchedule(scope=scope), _signing_days(scope).first()


@transaction.atomic
def set_schedule(*, actor, scope, expected_revision, first_due, interval_days, reason):
    actor = access_reviews.reviewer(actor)
    _require_unrestricted(actor)
    if scope not in AccessScope.values:
        raise ValidationError("Choose staff or client portal accounts.")
    reason = access_reviews.text_value(
        reason, "reason", "A reason", reviews.TEXT_LIMIT, required=True
    )
    if interval_days is not None and (
        type(interval_days) is not int or not 1 <= interval_days <= reviews.MOST_INTERVAL
    ):
        raise ValidationError({"interval_days": f"Choose from 1 to {reviews.MOST_INTERVAL} days."})
    if first_due is not None:
        if type(first_due) is not date:
            raise ValidationError({"first_due": "Enter a date."})
        if interval_days is None:
            raise ValidationError({"interval_days": "Enter the interval or clear the first date."})

    # The scope key serializes two first saves, too. A refused save rolls back any new row.
    stored, _ = AccessReviewSchedule.objects.select_for_update().get_or_create(scope=scope)
    if type(expected_revision) is not int or stored.revision != expected_revision:
        raise ValidationError(
            "The schedule changed. Compare your entries with the current schedule and save again."
        )
    if interval_days is not None:
        if _signing_days(scope).exists():
            # An earlier first date is no longer editable once the scope has been signed.
            first_due = stored.first_due
        elif first_due is None:
            raise ValidationError({"first_due": "Enter the first review date."})
    if stored.interval_days == interval_days and stored.first_due == first_due:
        raise ValidationError("Change the schedule before saving.")
    before = snapshot(stored)
    stored.first_due = first_due
    stored.interval_days = interval_days
    stored.revision += 1
    stored.save()
    record_event(
        actor=actor,
        action=CHANGED,
        obj=stored,
        before=before,
        after=snapshot(stored),
        reason=reason,
    )
    return stored
