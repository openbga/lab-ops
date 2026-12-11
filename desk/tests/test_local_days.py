"""Ticket calendar days for the same instants at different performing laboratories."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core import dashboards
from core.models import AuditEvent
from desk import jobs, services
from desk.lists import view_queryset
from desk.local_days import after_days, local_day
from desk.models import ServiceRequest, Status
from desk.saved_views import clean_filters
from desk.story import happened_at
from locations.models import PerformingLaboratory, Region
from teams.models import ensure_default_team

from .test_auto_close import set_period, status_of
from .test_contract import new_request

pytestmark = pytest.mark.django_db


@pytest.fixture
def second_lab():
    return PerformingLaboratory.objects.create(
        name="Example East", code="EAST", timezone="America/New_York"
    )


@pytest.mark.parametrize(
    ("resolved", "due"),
    [
        # Same local noon on a 23-hour and a 25-hour day.
        (datetime(2026, 3, 7, 17, tzinfo=UTC), datetime(2026, 3, 8, 16, tzinfo=UTC)),
        (datetime(2026, 10, 31, 16, tzinfo=UTC), datetime(2026, 11, 1, 17, tzinfo=UTC)),
        # Missing 02:30 becomes 03:30. Repeated 01:30 is the second one.
        (datetime(2026, 3, 7, 7, 30, tzinfo=UTC), datetime(2026, 3, 8, 7, 30, tzinfo=UTC)),
        (datetime(2026, 10, 31, 5, 30, tzinfo=UTC), datetime(2026, 11, 1, 6, 30, tzinfo=UTC)),
    ],
)
def test_close_at_the_same_local_time(agent, category, second_lab, resolved, due, settings):
    settings.TIME_ZONE = "UTC"
    set_period(1)
    ticket = new_request(agent, category)
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        status=Status.RESOLVED, resolved_at=resolved, laboratory=second_lab
    )
    with timezone.override("Asia/Tokyo"):
        assert jobs.close_resolved_tickets(due - timedelta(microseconds=1)) == {"closed": 0}
        assert not AuditEvent.objects.filter(action="jobs.system_account_created").exists()
        assert jobs.close_resolved_tickets(due) == {"closed": 1}
    assert status_of(ticket) == Status.CLOSED


def test_first_laboratory_keeps_elapsed_days_until_a_second_is_added(agent, category, settings):
    settings.TIME_ZONE = "America/New_York"
    set_period(1)
    ticket = new_request(agent, category)
    Region.objects.create(name="Example region")
    resolved = datetime(2026, 3, 7, 17, tzinfo=UTC)
    ServiceRequest.objects.filter(pk=ticket.pk).update(status=Status.RESOLVED, resolved_at=resolved)
    due = resolved + timedelta(hours=23)
    assert jobs.close_resolved_tickets(due) == {"closed": 0}
    # The existing ticket uses its laboratory's blank zone, hence the organization's.
    PerformingLaboratory.objects.create(name="Example West", code="WEST", timezone="UTC")
    assert jobs.close_resolved_tickets(due) == {"closed": 1}


def test_a_changed_zone_is_rechecked_after_discovery(agent, category, second_lab, monkeypatch):
    set_period(1)
    ticket = new_request(agent, category)
    resolved = datetime(2026, 3, 7, 17, tzinfo=UTC)
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        status=Status.RESOLVED, resolved_at=resolved, laboratory=second_lab
    )
    real = jobs.system_account

    def change_zone():
        PerformingLaboratory.objects.filter(pk=second_lab.pk).update(timezone="UTC")
        return real()

    monkeypatch.setattr(jobs, "system_account", change_zone)
    assert jobs.close_resolved_tickets(resolved + timedelta(hours=23)) == {"closed": 0}
    assert status_of(ticket) == Status.RESOLVED
    assert jobs.close_resolved_tickets(resolved + timedelta(days=1)) == {"closed": 1}


def test_resolved_projection_and_recent_closures(agent, category, second_lab, settings):
    settings.TIME_ZONE = "UTC"
    ticket = new_request(agent, category)
    first = datetime(2026, 3, 7, 4, 30, tzinfo=UTC)  # 23:30 on March 6 locally
    rows = ServiceRequest.objects.filter(pk=ticket.pk)
    rows.update(status=Status.CLOSED, resolved_at=first, closed_at=first, laboratory=second_lab)
    expiry = datetime(2026, 3, 14, 3, 30, tzinfo=UTC)
    result = rows.annotate(due=after_days("resolved_at", 7), day=local_day("due")).get()
    assert (result.due, result.day) == (expiry, date(2026, 3, 13))
    params = {"view": "recently-closed"}
    assert view_queryset(agent, params, now=expiry).exists()
    assert not view_queryset(agent, params, now=expiry + timedelta(microseconds=1)).exists()


def test_waiting_and_age_use_the_tickets_own_midnights(
    client, agent, category, join, second_lab, settings
):
    settings.TIME_ZONE = "UTC"
    join(agent, ensure_default_team())
    # On January 9, the wait began on January 1 in New York but January 2 in UTC.
    start = datetime(2026, 1, 2, 2, tzinfo=UTC)
    now = datetime(2026, 1, 9, 6, tzinfo=UTC)
    with happened_at(start):
        east = new_request(agent, category)
        main = new_request(agent, category)
        for ticket in (east, main):
            services.take(actor=agent, request=ticket, expected_revision=1)
            services.change_status(
                actor=agent, request=ticket, expected_revision=2, status=Status.WAITING_CLIENT
            )
    ServiceRequest.objects.filter(pk=east.pk).update(laboratory=second_lab)
    client.force_login(agent)
    with happened_at(now):
        reading = dashboards.read(agent, {}, now)
        row = dashboards.count_row(dashboards.WAITING_ON_CLIENT, reading)
        assert row.count == 1 and row.oldest_age == "8 days ago"
        assert row.params["waiting_over"] == 7
        page = client.get(row.url)
        assert [item.pk for item in page.context["page_obj"]] == [east.pk]
        assert "Minimum ticket age" in page.text
        board = client.get(reverse("dashboard"))
        assert "Oldest waiting" in board.text and row.oldest_age in board.text
        assert not any(item.failed for item in board.context["queues"])
        listed = view_queryset(agent, {"view": "all", "age_min": 2, "age_max": 7}, now)
        assert [item.pk for item in listed] == [main.pk]
        assert clean_filters({"age_max": "0"}, agent) == {"age_max": "0"}
        invalid = client.get(reverse("desk:request-list"), {"age_min": 8, "age_max": 7})
        assert "age_max" in invalid.context["filter_form"].errors
