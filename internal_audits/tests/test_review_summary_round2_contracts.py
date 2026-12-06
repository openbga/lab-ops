"""Adjacent cases for the documented reporting window, route and programme period."""

from datetime import UTC, date, datetime, timedelta
from itertools import pairwise

import pytest
from django.urls import reverse
from django.utils import timezone

from core import modules
from internal_audits.tests.test_programme_services import add, approve, write
from internal_audits.tests.test_review_summary_round1_counts import period_help_and_coverage
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db
SUMMARY = reverse("internal_audits:summary")


@pytest.mark.parametrize(
    ("first", "last", "audits", "lengths"),
    [
        (date(2027, 2, 25), date(2027, 2, 28), 4, [1, 1, 1, 1]),
        (date(2027, 2, 25), date(2027, 2, 28), 5, [1, 1, 1, 1]),
        (date(2027, 2, 22), date(2027, 2, 28), 3, [2, 2, 3]),
        (date(2027, 1, 1), date(2027, 2, 28), 2, [31, 28]),
        (date(2027, 1, 15), date(2027, 3, 14), 2, [29, 30]),
    ],
    ids=["as-many-as-days", "more-than-days", "indivisible-days", "calendar-months", "midmonth"],
)
def test_parts_and_days_agree_with_programme_coverage(
    client, modules_on, sup, tech, first, last, audits, lengths
):
    programme = write(sup, period_from=first, period_to=last)
    add(programme, sup, audits_due=audits)
    approve(programme, sup)
    shown, coverage, help_text = period_help_and_coverage(client, tech, programme)
    assert shown["due"] == sum(shown["by_state"]) == len(lengths)
    assert [(part.last - part.first).days + 1 for part in coverage.windows] == lengths
    assert coverage.windows[0].first == first and coverage.windows[-1].last == last
    for left, right in pairwise(coverage.windows):
        assert left.last + timedelta(days=1) == right.first
    assert "one part for each day" in help_text and "at most one day" in help_text


@pytest.mark.parametrize("active_zone", ["America/New_York", "Asia/Tokyo"])
def test_quality_and_audit_summaries_cover_the_same_laboratory_months(
    client, settings, modules_on, tech, active_zone
):
    """Adapted after round 2 (finding 2): the documentation no longer says the audit summary
    counts the quality summary's months; it counts the laboratory's months whatever zone is
    active (the application activates none), and the quality summary agrees in the laboratory's
    own zone."""
    settings.TIME_ZONE = "America/New_York"
    with timezone.override(active_zone), happened_at(datetime(2028, 1, 1, 1, tzinfo=UTC)):
        client.force_login(tech)
        audits = client.get(SUMMARY)
        quality = client.get(reverse("nonconformance:summary"))
    assert audits.status_code == quality.status_code == 200
    audit_start = audits.context["counts"]["first"]
    quality_start = quality.context["counts"]["first"]
    assert audit_start == date(2027, 1, 1)
    if active_zone == settings.TIME_ZONE:
        assert audit_start == quality_start, (
            f"First month: audit {audit_start}, quality {quality_start}"
        )


def test_disabled_summary_cache_header_matches_route_docstring(client, settings, modules_on, admin):
    """Adapted after round 2 (finding 3): the route helper now says that while the module is off
    the address is answered exactly as an unknown address, and that it is never stored while the
    module is on."""
    settings.DEBUG = False
    on = client.head(SUMMARY)
    assert on.status_code == 302 and "no-store" in on.headers["Cache-Control"]
    modules.set_enabled(
        actor=admin,
        key="internal_audits",
        enabled=False,
        expected_revision=1,
        reason="Finish the synthetic programme.",
    )
    disabled = client.head(SUMMARY)
    assert disabled.status_code == 404 and disabled.content == b""
    control = client.head("/nonexistent-review-address/")
    cache = disabled.headers.get("Cache-Control")
    assert control.status_code == 404 and control.content == b""
    assert cache == control.headers.get("Cache-Control")
