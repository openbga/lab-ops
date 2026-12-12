from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from django.utils import timezone

from nonconformance.indicator_periods import period_for, this_month


def test_periods_are_anchored_to_the_first_month_across_a_year_boundary():
    indicator = SimpleNamespace(starts_on=date(2023, 11, 1), review_months=3, ends_on=None)
    period = period_for(indicator, date(2024, 1, 1))
    assert period.months() == (date(2023, 11, 1), date(2023, 12, 1), date(2024, 1, 1))
    assert period.previous_start is None
    assert period.due_on == date(2024, 2, 29)
    assert period.next_start == date(2024, 2, 1)
    assert not period.complete(period.end)
    assert period.complete(period.next_start)
    assert period_for(indicator, period.next_start).previous_start == period.start


def test_retirement_keeps_a_short_final_period_and_no_later_months():
    indicator = SimpleNamespace(
        starts_on=date(2024, 4, 1), review_months=12, ends_on=date(2025, 5, 1)
    )
    final = period_for(indicator, indicator.ends_on)
    assert final.months() == (date(2025, 4, 1), date(2025, 5, 1))
    assert final.previous_start == indicator.starts_on
    assert final.due_on == date(2025, 6, 30)
    assert final.next_start is None
    for month in (date(2024, 3, 1), date(2025, 6, 1), date(2025, 4, 10), None):
        with pytest.raises(ValueError):
            period_for(indicator, month)


def test_month_follows_the_deployment_calendar(settings):
    settings.TIME_ZONE = "America/New_York"
    with timezone.override("Asia/Tokyo"):
        assert this_month(datetime(2026, 1, 1, 1, tzinfo=UTC)) == date(2025, 12, 1)
