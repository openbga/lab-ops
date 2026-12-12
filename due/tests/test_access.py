"""Only whole-scope signatures count for the access review date."""

# ruff: noqa: F811 - shared fixtures
from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from audit_review.access_review_schedule import set_schedule
from audit_review.models import AccessScope
from audit_review.tests.conftest import (  # noqa: F401
    clinic,
    enable_limits,
    make_user,
    reviewer,
    supervisor,
)
from audit_review.tests.test_access_reviews import sign
from due import access
from due.common import project
from due.sources import items, scope_for
from locations.models import Region
from teams.models import Team

pytestmark = pytest.mark.django_db
FIRST = date(2026, 1, 2)


def schedule(actor, scope):
    set_schedule(
        actor=actor,
        scope=scope,
        first_due=FIRST,
        interval_days=10,
        expected_revision=0,
        reason="Schedule whole accounts review",
    )


def rows(user, **options):
    scope = scope_for(user, **options)
    return {
        row["identity"]: row for source in access.sources(scope) for row in project(source, scope)
    }


def test_review_visibility_and_team_scope(reviewer, supervisor):
    assert not rows(reviewer)
    for scope in AccessScope.values:
        schedule(reviewer, scope)
    due = [row for row in items(scope_for(reviewer)) if row["kind"] == "access-review"]
    assert {row["number"] for row in due} == set(AccessScope.values)
    assert not rows(supervisor, supervising=True)
    assert not rows(reviewer, team=Team.objects.create(name="Reviewers"))
    (source,) = access.sources(scope_for(reviewer))
    assert source.url("staff", "staff") == reverse("access_review:reviews")
    enable_limits(reviewer, Region.objects.create(name="Northern service"))
    assert set(rows(reviewer, supervising=True)) == {AccessScope.STAFF}
    assert list(source.rows.values_list("scope", flat=True)) == [AccessScope.STAFF]
    reviewer.user_permissions.clear()
    assert not rows(reviewer)


def test_last_whole_signature_and_laboratory_midnight(settings, reviewer, make_user, clinic):
    settings.TIME_ZONE = "America/New_York"
    make_user("portal", client=clinic)
    for scope in AccessScope.values:
        schedule(reviewer, scope)
    midnight = datetime(2026, 1, 3, 5, tzinfo=UTC)
    with timezone.override("Asia/Tokyo"):
        assert not rows(reviewer, now=midnight - timedelta(seconds=1))["staff"]["late"]
        assert rows(reviewer, now=midnight)["staff"]["late"]
        sign(reviewer, AccessScope.PORTAL, clinic)
        assert rows(reviewer)["portal"]["deadline"] == FIRST
        whole = sign(reviewer, AccessScope.PORTAL)
        day = timezone.localdate(whole.signed_at, timezone.get_default_timezone())
        assert rows(reviewer)["portal"]["deadline"] == day + timedelta(days=10)
        assert rows(reviewer)["staff"]["deadline"] == FIRST
