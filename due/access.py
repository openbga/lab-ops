"""Access reviews apply to eligible reviewers, with no assigned team."""

from django.urls import reverse

from accounts.roles import REVIEW_CAPABILITY
from audit_review.access_review_schedule import scheduled_reviews

from .common import Source


def sources(scope):
    if not scope.team and REVIEW_CAPABILITY in scope.capabilities:
        yield Source(
            key="access-review",
            label="Access review",
            rows=scheduled_reviews(scope.user),
            day="due_on",
            url=lambda obj, target: reverse("access_review:reviews"),
        )
