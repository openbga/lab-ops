"""Laboratory-wide access, calendar boundaries and permanent indicator history."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from accounts.models import User
from core.models import AuditEvent, RecordRevision
from core.modules import ModuleOff
from desk.problem_reasons.models import ProblemReason
from desk.story import happened_at
from jobs.actor import system_account
from locations.models import Region
from nonconformance import indicators
from nonconformance.indicator_models import Direction, Indicator, IndicatorValue, Measure
from nonconformance.indicator_periods import shift, this_month
from nonconformance.tests.test_review_trends_round3_writers import (
    background,
    wait_for_database_lock,
)
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]
REASON = "The office register was corrected."


def create(actor, **changes):
    details = dict(
        name="Office checks",
        definition="Checks recorded in the office register.",
        owner=actor,
        starts_on=shift(this_month(), -2),
        review_months=2,
        measure=Measure.MANUAL,
        target=Decimal("5.0001"),
        unit="checks",
        direction=Direction.MINIMUM,
    )
    return indicators.create_indicator(actor=actor, **{**details, **changes})


@pytest.fixture
def indicator(lead):
    return create(lead)


def record(actor, indicator, **changes):
    details = dict(
        expected_revision=indicator.revision,
        month=indicator.starts_on,
        value=Decimal("4.1000"),
        note="Count from register.",
    )
    return indicators.record_value(actor=actor, indicator=indicator, **{**details, **changes})


def review(actor, indicator, **changes):
    details = dict(
        expected_revision=indicator.revision,
        period_start=indicator.starts_on,
        action="Ask for the updated register.",
    )
    return indicators.record_review(actor=actor, indicator=indicator, **{**details, **changes})


def test_only_current_human_supervisors_can_read_own_or_change(
    lead, admin, tech, portal, no_role, indicator, module_on
):
    machine = system_account()
    machine.groups.add(*lead.groups.all())
    portal.groups.add(*lead.groups.all())
    User.objects.filter(pk=machine.pk).update(is_active=True)
    old = indicators.visible_indicators(lead)
    User.objects.filter(pk=lead.pk).update(is_active=False)
    assert not old.exists()
    assert list(indicators.owners()) == [admin]
    for actor in (lead, machine, no_role, tech, portal):
        assert not indicators.can_manage(actor)
        with pytest.raises(PermissionDenied):
            indicators.visible_indicators(actor)
        with pytest.raises(PermissionDenied):
            create(actor)
        with pytest.raises(PermissionDenied):
            record(actor, indicator)
        with pytest.raises(ValidationError, match="owner"):
            create(admin, owner=actor)
    old = indicators.visible_indicators(admin)
    module_on.is_enabled = False
    module_on.save()
    assert not old.exists()
    with pytest.raises(ModuleOff):
        indicators.visible_indicators(admin)
    with pytest.raises(ModuleOff):
        review(admin, indicator)
    with pytest.raises(ModuleOff):
        create(admin)


def test_region_access_applies_to_reads_writes_and_assignments(lead, admin, indicator):
    old = indicators.visible_indicators(lead)
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(
        user=lead, region=Region.objects.create(name="East"), granted_by=admin
    )
    grant = RegionGrant.objects.create(user=admin, granted_by=admin)
    assert not old.exists()
    assert list(indicators.owners()) == [admin]
    with pytest.raises(PermissionDenied):
        review(lead, indicator)
    with pytest.raises(ValidationError, match="owner"):
        create(admin, owner=lead)
    assert list(indicators.visible_indicators(admin)) == [indicator]
    grant.ends_at = timezone.now() - timedelta(days=1)
    grant.save()
    with pytest.raises(PermissionDenied):
        record(admin, indicator)


def test_creation_validates_target_interval_and_measure_specific_fields(admin):
    for fields in (
        {"name": " "},
        {"definition": "x" * 2001},
        {"unit": "\t"},
        {"target": Decimal("NaN")},
        {"target": Decimal("1.00001")},
        {"target": 0.1},
        {"target": 10**14},
        {"direction": "other"},
        {"measure": "other"},
        {"measure": Measure.TICKETS},
        {"measure": Measure.TICKETS, "unit": "", "target": -1},
        {"measure": Measure.TICKETS, "unit": "", "target": Decimal("1.1")},
        {"measure": Measure.RESPONSES, "unit": "", "target": Decimal("100.01")},
        {"measure": Measure.RESOLUTIONS, "unit": "", "target": -1},
        {"measure": Measure.PROBLEMS, "unit": "", "target": 1},
        {"review_months": 13},
        {"review_months": True},
        {"review_months": 0},
        {"starts_on": this_month().replace(day=2)},
        {"starts_on": shift(this_month(), 1)},
    ):
        with pytest.raises(ValidationError):
            create(admin, **fields)
    assert not Indicator.objects.exists()
    indicator = create(admin, measure=Measure.TICKETS, unit="", target=0)
    with pytest.raises(ValidationError):
        record(admin, indicator)
    assert review(admin, indicator).period_start == indicator.starts_on


def test_reason_must_be_current_and_unrestricted(lead, group):
    category = RequestCategory.objects.create(
        key="requisition-information", name="Requisition", parent=group
    )
    reason = ProblemReason.objects.create(category=category, name="Reference", updated_by=lead)
    with pytest.raises(ValidationError, match="problem_reason"):
        create(lead, problem_reason=reason)
    details = dict(measure=Measure.PROBLEMS, unit="", target=1, problem_reason=reason)
    group.is_active = False
    group.save()
    assert not indicators.problem_reasons().exists()
    with pytest.raises(ValidationError, match="problem_reason"):
        create(lead, **details)
    group.is_active = True
    group.save()
    category.is_restricted = True
    category.save()
    assert not indicators.problem_reasons().exists()
    with pytest.raises(ValidationError, match="problem_reason"):
        create(lead, **details)
    category.is_restricted = False
    category.save()
    ProblemReason.objects.filter(pk=reason.pk).update(retired_at=timezone.now(), revision=2)
    with pytest.raises(ValidationError, match="problem_reason"):
        create(lead, **details)


def test_definition_only_changes_with_a_reason_and_current_revision(lead, admin, indicator):
    assert str(indicator) == f"QI-{indicator.pk:06d}"
    details = dict(
        actor=lead,
        indicator=indicator,
        expected_revision=1,
        name=indicator.name,
        definition=indicator.definition,
        owner=lead,
        reason=REASON,
    )
    with pytest.raises(ValidationError, match="Change at least"):
        indicators.update_indicator(**details)
    with pytest.raises(ValidationError, match="reason"):
        indicators.update_indicator(**{**details, "reason": " ", "owner": admin})
    changed = indicators.update_indicator(**{**details, "owner": admin})
    assert changed.owner == admin and changed.revision == 2
    with pytest.raises(ValidationError, match="changed"):
        indicators.update_indicator(**details)


def test_entries_require_completed_month_and_reviews_a_completed_aligned_period(lead, indicator):
    for month in (this_month(), shift(indicator.starts_on, -1), indicator.starts_on.replace(day=2)):
        with pytest.raises(ValidationError):
            record(lead, indicator, month=month)
    for change in ({"note": " "}, {"value": True}, {"value": Decimal("0.00001")}):
        with pytest.raises(ValidationError):
            record(lead, indicator, **change)
    for start in (this_month(), shift(indicator.starts_on, 1)):
        with pytest.raises(ValidationError):
            review(lead, indicator, period_start=start)
    with pytest.raises(ValidationError, match="action"):
        review(lead, indicator, action=" ")
    decision = review(lead, indicator)
    assert not indicator.values.exists()
    with pytest.raises(ValidationError, match="changed"):
        record(lead, indicator)
    reading = record(lead, indicator, expected_revision=2, value=Decimal("-99999999999999.9999"))
    reading.refresh_from_db()
    assert reading.value == Decimal("-99999999999999.9999")
    assert reading.recorded_at > decision.recorded_at
    indicator.refresh_from_db()
    assert indicator.revision == 3
    with pytest.raises(ValidationError, match="Change at least"):
        review(lead, indicator, reason=REASON)


def test_retirement_includes_last_deployment_month_and_shortens_final_period(lead, settings):
    settings.TIME_ZONE = "America/New_York"
    first, last = date(2024, 10, 1), date(2024, 11, 1)
    with timezone.override("Asia/Tokyo"), happened_at(datetime(2024, 12, 1, 4, tzinfo=UTC)):
        indicator = create(lead, starts_on=first, review_months=3)
        retire = dict(actor=lead, indicator=indicator, expected_revision=1)
        with pytest.raises(ValidationError, match="reason"):
            indicators.retire_indicator(**retire, reason=" ")
        retired = indicators.retire_indicator(**retire, reason="The register closed.")
        assert retired.ends_on == last
        with pytest.raises(ValidationError):
            review(lead, retired)
    with happened_at(datetime(2025, 1, 2, tzinfo=UTC)):
        with pytest.raises(ValidationError, match="retired"):
            indicators.retire_indicator(
                actor=lead, indicator=retired, expected_revision=2, reason=REASON
            )
        with pytest.raises(ValidationError):
            record(lead, retired, month=shift(last, 1))
        record(lead, retired, month=last)
        assert review(lead, retired, expected_revision=3).period_end == last


def test_missing_audit_rolls_back_correction_and_parent_revision(indicator, lead, monkeypatch):
    entry = record(lead, indicator)
    before = AuditEvent.objects.count(), RecordRevision.objects.count()
    monkeypatch.setattr(indicators, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="No change event"):
        record(lead, indicator, expected_revision=2, value=7, reason=REASON)
    entry.refresh_from_db()
    indicator.refresh_from_db()
    assert indicator.revision == 2 and entry.revision == 1 and entry.value == Decimal("4.1")
    assert (AuditEvent.objects.count(), RecordRevision.objects.count()) == before


def test_database_keeps_measurement_settings_and_entry_identity(lead, indicator):
    definitions = Indicator.objects.filter(pk=indicator.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        definitions.delete()
    for change in (
        {"revision": 3},
        {"target": 2},
        {"starts_on": this_month()},
        {"review_months": 3},
        {"unit": "hours"},
        {"direction": Direction.MAXIMUM},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            definitions.update(**{"revision": 2, **change})

    record(lead, indicator)
    review(lead, indicator, expected_revision=2)
    for entries, moved in (
        (indicator.values.all(), {"month": this_month()}),
        (indicator.reviews.all(), {"period_end": this_month()}),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            entries.delete()
        with pytest.raises(DatabaseError), transaction.atomic():
            entries.update(revision=2, **moved)
        with pytest.raises(DatabaseError), transaction.atomic():
            entries.update(revision=1)
    automatic = create(lead, measure=Measure.NONCONFORMANCES, unit="", target=10)
    with pytest.raises(DatabaseError, match="manual indicator"), transaction.atomic():
        IndicatorValue.objects.create(
            indicator=automatic, month=automatic.starts_on, value=3, note="Office", recorded_by=lead
        )
    with pytest.raises(DatabaseError, match="review interval"), transaction.atomic():
        automatic.reviews.create(
            period_start=automatic.starts_on,
            period_end=automatic.starts_on,
            action="Check",
            recorded_by=lead,
        )
    indicators.retire_indicator(actor=lead, indicator=indicator, expected_revision=3, reason=REASON)
    with pytest.raises(DatabaseError, match="retired"), transaction.atomic():
        definitions.update(retired_at=None, revision=5)


def test_cannot_reverse_migration_with_indicator_history(indicator):
    with pytest.raises(IrreversibleError, match="Quality indicators"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("nonconformance", "0017_proficiency_event")])
    indicator.refresh_from_db()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("write", "correction", "competing"),
    [(record, {"value": 6}, {"value": 9}), (review, {"action": "Confirm."}, {"action": "Wait."})],
)
def test_only_one_concurrent_correction_commits(
    lead, admin, indicator, write, correction, competing
):
    entry = write(lead, indicator)
    indicator.refresh_from_db()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            winner = write(admin, indicator, reason=REASON, **correction)
            waiting, pid = background(
                pool, lambda: write(lead, indicator, reason=REASON, **competing)
            )
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="changed"):
            waiting.result(timeout=15)
    entry.refresh_from_db()
    indicator.refresh_from_db()
    assert entry == winner and entry.recorded_by == admin
    assert entry.revision == 2 and indicator.revision == 3
    assert (
        AuditEvent.objects.filter(
            object_type=entry._meta.label_lower, actor=admin, reason=REASON
        ).count()
        == 1
    )


@pytest.mark.django_db(transaction=True)
def test_pending_role_removal_refuses_assignment_and_queued_write(lead, admin, indicator):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            lead.groups.clear()
            assignment, _ = background(pool, lambda: create(admin, owner=lead))
            with pytest.raises(ValidationError, match="owner"):
                assignment.result(timeout=15)
            waiting, pid = background(pool, lambda: review(lead, indicator))
            wait_for_database_lock(pid)
        with pytest.raises(PermissionDenied):
            waiting.result(timeout=15)
    assert not indicator.reviews.exists()
