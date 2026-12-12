"""Match the dates on the register, including holds and partial calendar months."""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from django.contrib.auth.models import Permission
from django.http import Http404
from django.test import override_settings
from django.utils import timezone

from accounts.roles import REVIEW_CAPABILITY
from core.models import AuditEvent
from desk.models import ServiceRequest, Status
from desk.tests.conftest import category as category
from desk.tests.conftest import group as group
from desk.tests.conftest import make_user as make_user
from desk.tests.test_contract import new_request
from retention import services, workspace
from retention.models import ReviewPeriod

from .test_domain import admin as admin
from .test_domain import hold, period


@pytest.mark.parametrize(
    ("start", "amount", "unit", "last_day"),
    [
        (date(2023, 1, 31), 1, "months", date(2023, 2, 28)),
        (date(2024, 1, 31), 1, "months", date(2024, 2, 29)),
        (date(2024, 2, 29), 1, "years", date(2025, 2, 28)),
        (date(2024, 2, 29), 4, "years", date(2028, 2, 29)),
        (date(2024, 2, 29), 1, "months", date(2024, 3, 29)),
        (date(2023, 12, 31), 61, "days", date(2024, 3, 1)),
    ],
)
def test_last_retained_day_and_database_boundary_agree(start, amount, unit, last_day):
    rule = ReviewPeriod(amount=amount, unit=unit)
    assert workspace.end_date(start, rule) == last_day
    assert workspace.end_date(None, rule) is None
    for offset in range(-4, 5):
        today = last_day + timedelta(days=offset)
        cutoff = workspace._cutoff(today, rule)
        assert workspace.end_date(cutoff, rule) < today
        assert workspace.end_date(cutoff + timedelta(days=1), rule) >= today
        assert (start <= cutoff) == (offset > 0)


def _closed(admin, category, at):
    ticket = new_request(admin, category)
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        status=Status.CLOSED, closed_at=at, resolved_at=at
    )
    return ticket


@pytest.mark.django_db
@override_settings(TIME_ZONE="America/New_York")
def test_due_filter_uses_the_deployment_day_even_for_a_reader_in_another_zone(
    admin, category, monkeypatch
):
    # 03:00 UTC on Feb 1 is still Jan 31 for this deployment.
    ticket = _closed(admin, category, datetime(2024, 2, 1, 3, tzinfo=UTC))
    period(admin, amount=1, unit="months")
    with timezone.override("Asia/Tokyo"):
        monkeypatch.setattr(timezone, "now", lambda: datetime(2024, 3, 1, 4, 59, tzinfo=UTC))
        assert not workspace.review(admin).page.paginator.count
        monkeypatch.setattr(timezone, "now", lambda: datetime(2024, 3, 1, 5, tzinfo=UTC))
        [row] = workspace.review(admin).page
    assert row.record_id == str(ticket.pk)
    assert row.retained_on == date(2024, 1, 31)
    assert row.due_on == date(2024, 2, 29)


@pytest.mark.django_db
def test_period_and_latest_hold_filter_before_counting_and_pagination(admin, category):
    old = timezone.now() - timedelta(days=900)
    first, second, third = [_closed(admin, category, old + timedelta(days=n)) for n in range(3)]
    active = new_request(admin, category)
    hold(admin, first)
    assert not workspace.review(admin).page.paginator.count
    assert workspace.review(admin, mode="all").page.paginator.count == 4
    assert workspace.review(admin, mode="held").page[0].reference == first.number
    period(admin)
    page = workspace.review(admin, per_page=1, page=2).page
    assert page.paginator.count == 2
    assert page[0].reference == third.number
    assert (
        workspace.review(admin, per_page=1, sort="-retained_on").page[0].reference == third.number
    )
    assert not workspace.review(admin, q=first.number).page
    assert not workspace.review(admin, q=active.number).page
    assert not workspace.item(admin, "tickets", active.pk).due_on
    hold(admin, first, held=False, expected_revision=1)
    assert [item.reference for item in workspace.review(admin).page] == [
        first.number,
        second.number,
        third.number,
    ]
    for query in (first.number.lower(), str(first.pk)):
        assert workspace.review(admin, q=query).page[0].reference == first.number
    for query in (first.subject, "File " + str(first.pk), "9" * 120):
        assert not workspace.review(admin, q=query).page
    cleared = period(admin, amount=None, unit="", expected_revision=1)
    assert services.current_periods()["tickets"] == cleared
    assert not workspace.review(admin).page.paginator.count


@pytest.mark.django_db
def test_uuid_reference_does_not_confuse_a_numeric_suffix_with_a_record_id(admin):
    admin.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=REVIEW_CAPABILITY)
    )
    change = AuditEvent.objects.create(
        id=UUID("7597cc25-4cda-4bc0-8355-123456789012"),
        actor=admin,
        action="example.updated",
        object_type="example.record",
        object_id="7",
    )
    for value in (str(change.pk), f"CHANGE {change.pk}"):
        [row] = workspace.review(admin, category="audit", mode="all", q=value).page
        assert row.record_id == str(change.pk)
        assert row.reference == f"Change {change.pk}"
    for value in ("Private title", f"Other {change.pk}", "123456789012"):
        assert not workspace.review(admin, category="audit", mode="all", q=value).page


@pytest.mark.django_db
def test_register_rejects_unknown_filters_and_invisible_sources(admin):
    for params in (
        {"category": "unknown"},
        {"mode": "unknown"},
        {"source": "ticket-files"},
        {"sort": "subject"},
        {"q": "x" * 201},
        {"category": "audit", "source": "changes"},
    ):
        with pytest.raises(Http404):
            workspace.review(admin, **params)
