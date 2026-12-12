"""The earliest completed review period still needing a decision, per indicator."""

from datetime import timedelta

from django.db.models import Case, DateField, Exists, F, OuterRef, Value, When
from django.db.models.functions import Cast, Least, TruncMonth
from django.urls import reverse
from django.utils import timezone

from documents.selectors import PlusMonths
from nonconformance import indicators
from nonconformance.indicator_models import Indicator, IndicatorReview

from .common import Source, register_number


def _awaiting_review(rows, current):
    # Reviews can be entered out of order. The first gap is either the start of
    # the schedule or the month after the earliest review without a successor.
    reviews = IndicatorReview.objects.filter(indicator_id=OuterRef("pk"))
    successor = IndicatorReview.objects.filter(
        indicator_id=OuterRef("indicator_id"),
        period_start=PlusMonths(OuterRef("period_end"), Value(1)),
    )
    gap = (
        reviews.filter(~Exists(successor))
        .order_by("period_start")
        .annotate(following=PlusMonths("period_end", Value(1)))
        .values("following")[:1]
    )
    start = Case(
        When(Exists(reviews.filter(period_start=OuterRef("starts_on"))), then=gap),
        default=F("starts_on"),
    )
    retirement = TruncMonth(
        "retired_at", output_field=DateField(), tzinfo=timezone.get_default_timezone()
    )
    # In PostgreSQL LEAST ignores the null retirement month on an active indicator.
    return (
        rows.annotate(review_start=start)
        .alias(review_end=Least(PlusMonths("review_start", F("review_months") - 1), retirement))
        .filter(review_start__lte=F("review_end"), review_end__lt=current)
        .annotate(due_on=Cast(PlusMonths("review_end", Value(2)) - timedelta(days=1), DateField()))
    )


def review_work(scope):
    # The count and reminders can check the grant inside their SQL statement.
    rows = Indicator.objects.filter(Exists(indicators.owners().filter(pk=scope.user.pk)))
    if not scope.supervising:
        rows = rows.filter(owner_id__in=scope.owners)
    return Source(
        key="indicator-review",
        label="Indicator review",
        rows=_awaiting_review(rows, scope.today.replace(day=1)),
        reference=register_number("QI-", "pk"),
        day="due_on",
        target="review_start",
        url=lambda obj, target: reverse(
            "nonconformance:indicator-detail", args=[obj], query={"period": target[:7]}
        ),
    )
