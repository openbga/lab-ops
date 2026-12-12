"""Live indicator figures across month boundaries and changes to the reader or source."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User
from core.modules import ModuleOff
from desk.models import ServiceRequest, Status
from desk.problem_reasons.models import ProblemReason
from desk.story import happened_at
from desk.tests.test_contract import new_request
from desk.tests.test_performance import move
from nonconformance import indicators, services
from nonconformance.indicator_models import Direction, Measure
from nonconformance.indicator_periods import period_for
from nonconformance.indicator_readings import MonthlyReading, readings
from nonconformance.models import Severity, Source
from region_access.models import RegionGrant, RegionPolicy
from service_levels.models import ServiceTarget
from taxonomy.models import RequestCategory

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]
NOV = date(2024, 11, 1)
DEC = date(2024, 12, 1)
START = datetime(2024, 11, 1, 4, tzinfo=UTC)
END = datetime(2024, 12, 1, 5, tzinfo=UTC)
NOW = END + timedelta(hours=12)
HOUR = timedelta(hours=1)
TICK = timedelta(microseconds=1)


@pytest.fixture(autouse=True)
def deployment(settings):
    settings.TIME_ZONE = "America/New_York"
    with happened_at(NOW):
        yield


def define(lead, measure, target="1", direction=Direction.MINIMUM, **kwargs):
    return indicators.create_indicator(
        actor=lead,
        owner=lead,
        name=measure.label,
        definition="Administrative activity this month.",
        starts_on=NOV,
        review_months=12,
        measure=measure,
        target=Decimal(target),
        direction=direction,
        **kwargs,
    )


def read(user, indicator, now=NOW):
    return readings(user, indicator, period_for(indicator, NOV), now=now)


@pytest.fixture
def ticket(lead, plain_category, quality_team):
    def open_at(at, category=plain_category):
        with happened_at(at):
            return new_request(
                lead, category, channel="email", team=quality_team, subject="Office hours"
            )

    return open_at


def test_openings_and_complaints_follow_deployment_days_and_current_scope(
    lead, admin, ticket, complaint_category, restricted_category
):
    opened = define(lead, Measure.TICKETS)
    complaints = define(lead, Measure.COMPLAINTS)
    ticket(START - TICK)
    ticket(START)
    complaint = ticket(END - TICK, complaint_category)
    ticket(END)
    ticket(END + 24 * HOUR)
    hidden = ticket(START, restricted_category)
    ServiceRequest.objects.filter(pk=hidden.pk).update(is_complaint=True)

    with timezone.override("Asia/Tokyo"):
        for reader in (lead, admin):
            assert read(reader, opened) == (
                MonthlyReading(NOV, 2, True),
                MonthlyReading(DEC, 1, True),
            )
            assert read(reader, complaints) == (
                MonthlyReading(NOV, 1, True),
                MonthlyReading(DEC, 0, False),
            )

    ServiceRequest.objects.filter(pk=complaint.pk).update(is_complaint=False)
    assert read(admin, complaints)[0].value == 0
    RequestCategory.objects.filter(pk=complaint_category.pk).update(is_restricted=True)
    assert read(admin, opened)[0].value == 1


def test_target_dates_exact_comparison_and_reopening(lead, admin, ticket, restricted_category):
    responses = define(lead, Measure.RESPONSES, "33.33", Direction.MAXIMUM)
    resolutions = define(lead, Measure.RESOLUTIONS, "66.67")
    move(ticket(START), START + HOUR)  # No target.
    ServiceTarget.objects.create(name="Office", first_response_minutes=30, resolution_minutes=60)
    move(ticket(START - HOUR / 2), START)
    resolved = move(ticket(START), START + HOUR)
    move(ticket(START), START + HOUR + TICK)
    move(ticket(START, restricted_category), START + HOUR / 2)
    move(ticket(START, restricted_category), START + 2 * HOUR)
    ticket(NOW)  # Pending today.

    for reader in (lead, admin):
        assert read(reader, responses) == (
            MonthlyReading(NOV, Decimal("33.33"), False, 1, 3),
            MonthlyReading(DEC, None, None, 0, 0),
        )
        assert read(reader, resolutions) == (
            MonthlyReading(NOV, Decimal("66.67"), False, 2, 3),
            MonthlyReading(DEC, None, None, 0, 0),
        )
    assert read(lead, responses, NOW + HOUR)[1] == MonthlyReading(DEC, Decimal(0), True, 0, 1)
    reopened = move(resolved, END, Status.OPEN)
    move(reopened, END + HOUR)
    assert read(lead, resolutions) == (
        MonthlyReading(NOV, Decimal(50), False, 1, 2),
        MonthlyReading(DEC, Decimal(0), False, 0, 1),
    )


def test_reason_identity_after_retirement_and_category_restriction(lead, admin, ticket, group):
    category = RequestCategory.objects.create(
        key="requisition-information", name="Requisition", parent=group
    )
    reason = ProblemReason.objects.create(category=category, name="Routing", updated_by=admin)
    other = ProblemReason.objects.create(category=category, name="Reference", updated_by=admin)
    indicator = define(lead, Measure.PROBLEMS, problem_reason=reason)
    for selected in (reason, other):
        row = ticket(START, category)
        ServiceRequest.objects.filter(pk=row.pk).update(problem_reason=selected)
    ProblemReason.objects.filter(pk=reason.pk).update(retired_at=NOW, revision=2)
    assert read(admin, indicator)[0].value == 1
    RequestCategory.objects.filter(pk=category.pk).update(is_restricted=True)
    assert read(admin, indicator)[0].value == 0


def test_nonconformances_count_by_raised_date(lead):
    indicator = define(lead, Measure.NONCONFORMANCES, direction=Direction.MAXIMUM)
    for at in (START - TICK, START, END - TICK, END):
        with happened_at(at):
            services.raise_nonconformance(
                actor=lead,
                title="Delayed handover",
                description="Office log updated late.",
                severity=Severity.MINOR,
                source=Source.INTERNAL,
            )
    with timezone.override("Asia/Tokyo"):
        assert read(lead, indicator) == (
            MonthlyReading(NOV, 2, False),
            MonthlyReading(DEC, 1, True),
        )


def test_manual_precision_missing_month_and_reloaded_definition(lead, admin):
    indicator = define(lead, Measure.MANUAL, "-0.1234", unit="hours")
    entry = indicators.record_value(
        actor=admin,
        indicator=indicator,
        expected_revision=indicator.revision,
        month=NOV,
        value=Decimal("-0.1234"),
        note="Difference from the office register.",
    )
    indicator.target = Decimal(0)
    november, december = read(lead, indicator)
    assert november == MonthlyReading(NOV, Decimal("-0.1234"), True, manual=entry)
    assert november.manual.recorded_by == admin
    assert november.manual.note == entry.note
    assert december == MonthlyReading(DEC, None, None)


def test_read_rechecks_access_including_stale_account_and_switch(lead, admin, agent, module_on):
    indicator = define(lead, Measure.TICKETS)
    with pytest.raises(PermissionDenied):
        read(agent, indicator)
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(PermissionDenied):
        read(lead, indicator)
    RegionGrant.objects.create(user=lead, granted_by=admin)
    assert read(lead, indicator)[0].value == 0
    User.objects.filter(pk=lead.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        read(lead, indicator)
    RegionGrant.objects.create(user=admin, granted_by=admin)
    module_on.is_enabled = False
    module_on.save()
    with pytest.raises(ModuleOff):
        read(admin, indicator)


def test_full_year_uses_one_ticket_aggregate(lead):
    indicator = define(lead, Measure.RESPONSES)
    with CaptureQueriesContext(connection) as queries:
        rows = read(lead, indicator, NOW.replace(year=2025))
    assert len(rows) == 12
    assert sum('FROM "desk_servicerequest"' in query["sql"] for query in queries) == 1
