"""As-of counting through the public rule, decision and job services on synthetic records."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from nonconformance import services, trends
from nonconformance.models import Trend
from nonconformance.tests.test_review_trends_round2 import (
    AFTER,
    BEFORE,
    ZONE,
    change,
    decide,
    retire,
    sweep_after_reading_clock,
    write,
)
from nonconformance.tests.test_trends import make_rule, many

CLOCK_LIMIT = (
    "Documented limit (round 3 of the review): the times come from the server's clock, which is "
    "assumed not to move backwards (docs/architecture.md, trend rules)."
)
OUTSIDE_WRITER_LIMIT = (
    "Documented limit (round 3 of the review): a rule written outside the services has no "
    "changed_at and a run counts it as it stands (docs/architecture.md, trend rules)."
)
READING_LIMIT = (
    "Documented limit (round 3 of the review): a run reads each record's source and area as "
    "they stand when it counts the rule, a moment after its clock (docs/architecture.md, trend "
    "rules)."
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("module_on")]


@pytest.fixture
def clock(monkeypatch, settings):
    settings.TIME_ZONE = ZONE.key
    moment = [BEFORE - timedelta(hours=2)]
    monkeypatch.setattr(timezone, "now", lambda: moment[0])
    return moment


@pytest.mark.xfail(
    strict=True,
    reason=OUTSIDE_WRITER_LIMIT,
)
def test_job_respects_creation_time_when_outside_writer_leaves_change_time_empty(lead, tech, clock):
    many(tech, 2, area="Receiving", at=clock[0])
    clock[0] = BEFORE
    rule = make_rule(lead, threshold=2)
    assert rule.changed_at is None
    past = trends.count_trends(now=BEFORE - timedelta(minutes=3))
    snapshots = list(Trend.objects.filter(rule=rule, reached_at__lt=rule.created_at))
    assert not snapshots, (
        f"Run reached {len(snapshots)} trend before the imported rule existed: {past}"
    )
    assert trends.count_trends(now=BEFORE)["trends"] == 1


def test_a_mid_run_retirement_is_not_counted_nor_left_for_the_next_run(
    lead, tech, clock, monkeypatch
):
    rule, _ = write(lead)
    many(tech, 2, at=clock[0], area="Receiving")
    clock[0] = BEFORE
    results = []
    original_job = trends.count_trends

    def observed_job():
        result = original_job()
        results.append(result)
        return result

    monkeypatch.setattr(trends, "count_trends", observed_job)
    with sweep_after_reading_clock(monkeypatch):
        clock[0] = AFTER
        retire(lead, rule)
    assert not Trend.objects.filter(rule=rule).exists()
    assert original_job()["rules"] == 0
    # Adopted in round 3: a rule retired during a run is not counted, and is not left for a next
    # run either (the Scheduled jobs help says so); the run reports nothing for it.
    assert results == [{"rules": 0, "trends": 0, "busy": 0}], results


@pytest.mark.xfail(
    strict=True,
    reason=CLOCK_LIMIT,
)
def test_threshold_change_after_clock_rollback_never_reaches_before_rule_creation(
    lead, tech, clock
):
    many(tech, 2, at=clock[0], area="Intake")
    clock[0] = AFTER
    rule, reached = write(lead, threshold=3)
    assert not reached
    clock[0] = BEFORE
    try:
        updated, reached = change(lead, rule, threshold=2)
    except ValidationError:
        return
    impossible = [item for item in reached if item.reached_at < rule.created_at]
    assert not impossible, (
        f"Revision {updated.revision} reached at {impossible[0].reached_at.isoformat()} "
        f"before the rule was written at {rule.created_at.isoformat()}"
    )


@pytest.mark.xfail(
    strict=True,
    reason=CLOCK_LIMIT,
)
def test_job_does_not_apply_a_clock_rollback_edit_before_the_previous_revision(lead, tech, clock):
    rule, _ = write(lead, threshold=4, days=7)
    clock[0] = AFTER
    previous, _ = change(lead, rule, name="Renamed at midnight")
    clock[0] = BEFORE - timedelta(minutes=2)
    try:
        latest, reached = change(lead, previous, threshold=2)
    except ValidationError:
        return
    assert not reached
    many(tech, 2, at=clock[0], area="Intake")
    trends.count_trends(now=BEFORE)
    early = Trend.objects.filter(
        rule=latest, rule_revision=latest.revision, reached_at__lt=previous.changed_at
    )
    assert not early.exists(), (
        f"Revision {latest.revision} reached before revision {previous.revision} was written"
    )


@pytest.mark.xfail(
    strict=True,
    reason=CLOCK_LIMIT,
)
def test_retired_filter_cannot_say_a_rule_retired_the_day_before_it_was_written(lead, clock):
    from nonconformance.trend_forms import rule_choices

    clock[0] = AFTER
    rule, _ = write(lead)
    clock[0] = BEFORE
    try:
        retired = retire(lead, rule)
    except ValidationError:
        return
    label = dict(rule_choices())[str(rule.pk)]
    assert retired.retired_at >= retired.created_at, label


@pytest.mark.xfail(
    strict=True,
    reason=CLOCK_LIMIT,
)
def test_rolling_clock_back_after_reach_cannot_put_next_trend_before_the_first(lead, tech, clock):
    rule, _ = write(lead, days=7)
    many(tech, 2, at=clock[0], area="Intake")
    clock[0] = AFTER
    assert trends.count_trends()["trends"] == 1
    first = Trend.objects.get(rule=rule)
    clock[0] = BEFORE
    many(tech, 2, at=clock[0], area="Intake")
    try:
        decide(lead, first)
    except ValidationError:
        return
    trends.count_trends()
    early = Trend.objects.filter(rule=rule, decision="", reached_at__lt=first.reached_at)
    assert not early.exists(), (
        f"A successor dated {BEFORE.isoformat()} precedes its predecessor dated {AFTER.isoformat()}"
    )


@pytest.mark.xfail(
    strict=True,
    reason=READING_LIMIT,
)
@pytest.mark.parametrize("field", ["area", "source"])
def test_job_does_not_reach_on_classification_corrected_after_its_clock(
    lead, tech, clock, monkeypatch, field
):
    rule, _ = trends.create_rule(
        actor=lead,
        name="Receiving records",
        sources=["internal"],
        grouping="area",
        period_days=7,
        threshold=2,
    )
    many(tech, 1, at=clock[0], area="Intake")
    (record,) = many(
        tech,
        1,
        at=clock[0],
        area="West" if field == "area" else "Intake",
        source="audit" if field == "source" else "internal",
    )
    clock[0] = BEFORE
    with sweep_after_reading_clock(monkeypatch):
        clock[0] = AFTER
        services.update_details(
            actor=lead,
            nc=record,
            expected_revision=record.revision,
            title=record.title,
            description=record.description,
            severity=record.severity,
            source="internal",
            area="Intake",
            reason="Receiving reclassified this record.",
        )
    early = Trend.objects.filter(rule=rule, reached_at__lt=AFTER)
    assert not early.exists(), (
        f"The {field} correction at {AFTER.isoformat()} supplied a member "
        f"of a trend dated {early.first().reached_at.isoformat()}"
    )
    trends.count_trends()
    assert Trend.objects.filter(rule=rule).count() == 1
