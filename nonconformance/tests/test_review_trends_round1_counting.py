"""Independent trend-count regressions. All records and accounts are synthetic."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import ValidationError
from django.db import connections, transaction
from django.utils import timezone

from jobs import actor as job_actor
from nonconformance import services, trends
from nonconformance.models import Nonconformance, Source, Trend, TrendCount, TrendRule

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def record(user, *, area="", source="internal", at=None):
    obj = services.raise_nonconformance(
        actor=user,
        title="Synthetic labelling discrepancy",
        description="Synthetic test record.",
        area=area,
        source=source,
        severity="minor",
    )
    if at:
        Nonconformance.objects.filter(pk=obj.pk).update(raised_at=at)
    return obj


def write(user, *, name="Synthetic count", grouping="all", sources=(), period=7, threshold=2):
    rule, reached = trends.create_rule(
        actor=user,
        name=name,
        sources=list(sources),
        grouping=grouping,
        period_days=period,
        threshold=threshold,
    )
    # Adopted in round 2: a scheduled run leaves a rule written after its clock to the next run,
    # and these tests run the job with a clock fixed in the past, so the rule is dated as written
    # long before it.
    TrendRule.objects.filter(pk=rule.pk).update(changed_at=datetime(2000, 1, 1, tzinfo=UTC))
    rule.refresh_from_db()
    return rule, reached


def participants(trend):
    return set(trend.counted.values_list("nonconformance_id", flat=True))


def another_connection(function):
    try:
        return function()
    finally:
        connections.close_all()


@pytest.mark.parametrize(
    ("zone", "first_at", "inside", "now"),
    [
        # The first two instants of 01:30 on the fall-back day are an hour apart.
        (
            "America/New_York",
            "2026-11-01T04:00",
            ["2026-11-01T05:30", "2026-11-01T06:30"],
            "2026-11-02T05:02",
        ),
        (
            "America/New_York",
            "2026-03-08T05:00",
            ["2026-03-08T06:59", "2026-03-08T07:00"],
            "2026-03-09T04:02",
        ),
        (
            "Asia/Kathmandu",
            "2026-06-14T18:15",
            ["2026-06-15T18:14", "2026-06-15T18:15"],
            "2026-06-15T18:17",
        ),
    ],
    ids=["fall-back", "spring-forward", "quarter-hour-offset"],
)
def test_count_uses_inclusive_laboratory_days_and_both_endpoints(
    settings, lead, tech, zone, first_at, inside, now
):
    settings.TIME_ZONE = zone

    def utc(value):
        return datetime.fromisoformat(value).replace(tzinfo=UTC)

    first_at, now = utc(first_at), utc(now)
    rule, _ = write(lead, period=2)
    record(tech, at=first_at - timedelta(microseconds=1))
    record(tech, at=now + timedelta(microseconds=1))
    expected = {record(tech, at=moment).pk for moment in [first_at, *map(utc, inside), now]}
    assert trends.count_trends(now=now)["trends"] == 1
    reached = Trend.objects.get(rule=rule)
    assert reached.counted_from == first_at.astimezone(ZoneInfo(zone)).date()
    assert reached.reached_at == now
    assert reached.count == len(expected)
    assert participants(reached) == expected


def test_laboratory_cutoff_uses_configured_zone_during_a_display_override(settings, lead, tech):
    """The domain count is defined in deployment TIME_ZONE, including when run from other code."""
    settings.TIME_ZONE = "America/New_York"
    rule, _ = write(lead, period=1)
    now = datetime(2026, 3, 9, 0, 30, tzinfo=UTC)  # 20:30 on March 8 in the laboratory
    record(tech, at=datetime(2026, 3, 8, 14, tzinfo=UTC))
    record(tech, at=now)
    with timezone.override("UTC"):
        result = trends.count_trends(now=now)
    assert result["trends"] == 1
    assert (
        Trend.objects.get(rule=rule).counted_from
        == now.astimezone(ZoneInfo(settings.TIME_ZONE)).date()
    )


@pytest.mark.parametrize(
    ("grouping", "expected_groups"),
    [
        ("all", [{0, 1, 2, 3, 4}]),
        ("area", [{0, 1, 2}]),
        ("source", [{0, 1, 3}, {2, 4}]),
        ("area_source", [{0, 1}]),
    ],
)
def test_rule_save_counts_only_eligible_sources_and_groups(lead, tech, grouping, expected_groups):
    inputs = [
        ("Cold\u2002\u2002Straße", "internal"),
        ("COLD STRASSE", "internal"),
        ("cold straße", "audit"),
        ("", "internal"),
        ("", "audit"),
        ("COLD STRASSE", "other"),
    ]
    ids = [record(tech, area=area, source=source).pk for area, source in inputs]
    rule, reached = write(lead, grouping=grouping, sources=["audit", "internal"])
    assert {frozenset(participants(trend)) for trend in reached} == {
        frozenset(ids[i] for i in group) for group in expected_groups
    }
    for trend in reached:
        assert (trend.grouping, trend.rule_name, trend.period_days, trend.threshold) == (
            grouping,
            rule.name,
            7,
            2,
        )
        assert trend.sources == ["internal", "audit"]
        assert trend.count == len(participants(trend))
    assert trends.count_trends()["trends"] == 0


def test_group_key_column_fits_normalization_of_a_supported_area():
    """Validate the writer's grouping result against the model, without inserting any history."""
    area_field = Nonconformance._meta.get_field("area")
    group_field = Trend._meta.get_field("group_key")
    # A Greek vowel with two diacritics has three code points after Unicode case folding.
    area = "ΐ" * area_field.max_length
    area_field.run_validators(area)
    key, _, label = trends._group("area_source", Source.EXTERNAL_ASSESSMENT, area)
    assert label == area
    group_field.run_validators(key)


def test_rule_names_that_differ_only_by_letter_case_are_refused(lead):
    name = "Straßenkontrolle"
    write(lead, name=name)
    with pytest.raises(ValidationError, match=trends.NAME_IN_USE):
        write(lead, name=name.upper())


def test_counted_records_stay_with_their_original_trend_after_a_correction(lead, tech):
    initial = [record(tech, area="Room A") for _ in range(2)]
    rule, (first,) = write(lead, grouping="area")
    for nc in initial:
        services.update_details(
            actor=lead,
            nc=nc,
            expected_revision=nc.revision,
            title=nc.title,
            description=nc.description,
            source="audit",
            severity=nc.severity,
            area="Room B",
            reason="The original area and source were transposed.",
        )
    room_b = record(tech, area="Room B", source="audit")
    waiting_records = [record(tech, area="Room A") for _ in range(2)]
    assert trends.count_trends()["trends"] == 0
    # Another rule independently counts the current sources and corrected area.
    _, (other,) = write(lead, name="Audit discrepancy", grouping="area_source", sources=["audit"])
    assert participants(other) == {room_b.pk, *(nc.pk for nc in initial)}
    trends.record_no_capa(actor=lead, trend=first, expected_revision=1, note="Reviewed.")
    assert trends.count_trends()["trends"] == 1
    second = Trend.objects.get(rule=rule, decision="")
    assert participants(second) == {nc.pk for nc in waiting_records}
    first.refresh_from_db()
    assert first.group_area == "Room A"
    assert participants(first) == {nc.pk for nc in initial}
    assert list(trends.counted_records(first).values_list("area", flat=True)) == ["Room B"] * 2


def test_threshold_of_999_counts_all_records_in_the_qualifying_group(lead, tech):
    rule, _ = write(lead, threshold=999)
    Nonconformance.objects.bulk_create(
        [
            Nonconformance(
                raised_by=tech,
                title="Synthetic discrepancy",
                description="Synthetic.",
                source="internal",
                severity="minor",
                number=f"NC-{number:06d}",
            )
            for number in range(10000, 10998)
        ]
    )
    assert trends.count_trends()["trends"] == 0
    record(tech)
    assert trends.count_trends()["trends"] == 1
    trend = Trend.objects.get(rule=rule)
    assert trend.count == trend.counted.count() == 999


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["change", "retire"])
def test_job_encountering_an_uncommitted_rule_save_rechecks_the_rule_next_run(lead, tech, action):
    rule, _ = write(lead, threshold=3)
    for _ in range(2):
        record(tech)
    ready, release = threading.Event(), threading.Event()

    def save():
        with transaction.atomic():
            if action == "change":
                trends.change_rule(
                    actor=lead,
                    rule=rule,
                    expected_revision=1,
                    name="Changed during run",
                    period_days=3,
                    threshold=2,
                    reason="Use the revised parameters.",
                )
            else:
                trends.retire_rule(
                    actor=lead, rule=rule, expected_revision=1, reason="Rule retired."
                )
            ready.set()
            assert release.wait(10)

    job_actor.system_account()
    with ThreadPoolExecutor(1) as pool:
        saving = pool.submit(another_connection, save)
        try:
            assert ready.wait(10)
            assert trends.count_trends() == {"busy": 1, "rules": 0, "trends": 0}
        finally:
            release.set()
        saving.result(timeout=10)
    assert trends.count_trends() == {"busy": 0, "rules": int(action == "change"), "trends": 0}
    if action == "change":
        trend = Trend.objects.get(rule=rule)
        assert (trend.rule_name, trend.period_days, trend.threshold, trend.count) == (
            "Changed during run",
            3,
            2,
            2,
        )
        assert TrendCount.objects.filter(rule=rule).count() == 2
    else:
        assert not Trend.objects.filter(rule=rule).exists()


@pytest.mark.django_db(transaction=True)
def test_following_trend_cannot_be_dated_while_previous_one_waited(lead, tech, monkeypatch):
    rule, _ = write(lead)
    for _ in range(2):
        record(tech)
    assert trends.count_trends()["trends"] == 1
    first = Trend.objects.get(rule=rule)
    for _ in range(2):
        record(tech)
    started, release = threading.Event(), threading.Event()
    original_account = job_actor.system_account

    def account(*args, **kwargs):
        # The sweep has picked its time and read the rule ids. Let the decision commit
        # before the sweep locks and counts this rule, as can happen in a multi-rule run.
        started.set()
        assert release.wait(10)
        return original_account(*args, **kwargs)

    with monkeypatch.context() as patch, ThreadPoolExecutor(1) as pool:
        patch.setattr(job_actor, "system_account", account)
        counting = pool.submit(another_connection, trends.count_trends)
        try:
            assert started.wait(10)
            trends.record_no_capa(
                actor=lead, trend=first, expected_revision=1, note="Separate causes."
            )
        finally:
            release.set()
        counting.result(timeout=10)
    # Deferring the group until the next sweep is also consistent with its earlier cutoff.
    trends.count_trends()
    first.refresh_from_db()
    following = Trend.objects.get(rule=rule, decision="")
    assert following.reached_at >= first.decided_at
    assert participants(following).isdisjoint(participants(first))


@pytest.mark.django_db(transaction=True)
def test_job_holding_rule_before_the_edit_keeps_one_original_snapshot(lead, tech, monkeypatch):
    rule, _ = write(lead)
    ids = {record(tech).pk for _ in range(2)}
    job_actor.system_account()
    locked, editing, release = threading.Event(), threading.Event(), threading.Event()
    domain_count, domain_lock = trends.count_rule, trends._lock_rule

    def count(locked_rule, *, now, actor):
        if actor.pk != lead.pk:
            locked.set()
            assert release.wait(10)
        return domain_count(locked_rule, now=now, actor=actor)

    def lock_for_edit(*args, **kwargs):
        editing.set()
        return domain_lock(*args, **kwargs)

    def edit():
        return trends.change_rule(
            actor=lead,
            rule=rule,
            expected_revision=1,
            name="Changed after job acquired rule",
            period_days=6,
            threshold=3,
            reason="Use new settings on subsequent counts.",
        )

    with monkeypatch.context() as patch, ThreadPoolExecutor(2) as pool:
        patch.setattr(trends, "count_rule", count)
        patch.setattr(trends, "_lock_rule", lock_for_edit)
        counting = pool.submit(another_connection, trends.count_trends)
        try:
            assert locked.wait(10)
            saving = pool.submit(another_connection, edit)
            assert editing.wait(10)
        finally:
            release.set()
        assert counting.result(timeout=10) == {"rules": 1, "trends": 1, "busy": 0}
        updated, reached = saving.result(timeout=10)
    assert (updated.period_days, updated.threshold, reached) == (6, 3, [])
    first = Trend.objects.get(rule=rule)
    assert (first.rule_name, first.period_days, first.threshold) == (rule.name, 7, 2)
    assert participants(first) == ids
