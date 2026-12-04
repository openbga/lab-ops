"""Independent round-two regression cases for counting, rule writers, labels and page dates."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from threading import Event
from zoneinfo import ZoneInfo

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from jobs import actor as jobs_actor
from nonconformance import trends
from nonconformance.models import Trend, TrendRule, compared
from nonconformance.tests.test_trends import many
from nonconformance.trend_forms import TrendFilter

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]
ZONE = ZoneInfo("America/New_York")
BEFORE = datetime(2026, 11, 3, 23, 59, 55, tzinfo=ZONE)
AFTER = BEFORE + timedelta(seconds=10)


def write(actor, name="Receiving check", threshold=2, grouping="area", days=1):
    return trends.create_rule(
        actor=actor, name=name, sources=[], grouping=grouping, period_days=days, threshold=threshold
    )


def change(actor, rule, *, name=None, threshold=None):
    return trends.change_rule(
        actor=actor,
        rule=rule,
        expected_revision=rule.revision,
        name=name or rule.name,
        threshold=threshold or rule.threshold,
        period_days=rule.period_days,
        reason="Reviewing the receiving procedure.",
    )


def retire(actor, rule):
    return trends.retire_rule(
        actor=actor, rule=rule, expected_revision=rule.revision, reason="Procedure replaced."
    )


def decide(actor, trend):
    return trends.record_no_capa(
        actor=actor, trend=trend, expected_revision=trend.revision, note="Independent corrections."
    )


@contextmanager
def sweep_after_reading_clock(monkeypatch):
    """Pause a real job after it gets the rule list, before it locks the first rule."""
    ready, release = Event(), Event()
    system_account = jobs_actor.system_account

    def paused_account(*args, **kwargs):
        ready.set()
        assert release.wait(15)
        return system_account(*args, **kwargs)

    def sweep():
        try:
            return trends.count_trends()
        finally:
            connections.close_all()

    jobs_actor.system_account()
    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
        patch.setattr(jobs_actor, "system_account", paused_account)
        run = pool.submit(sweep)
        try:
            assert ready.wait(15)
            yield
        finally:
            release.set()
        run.result(timeout=15)


@pytest.fixture
def sweep_clock(monkeypatch, settings):
    settings.TIME_ZONE = ZONE.key
    clock = [BEFORE - timedelta(hours=1)]
    monkeypatch.setattr(timezone, "now", lambda: clock[0])
    return clock


@pytest.fixture
def midnight_successor(lead, tech, sweep_clock, monkeypatch):
    many(tech, 2, at=sweep_clock[0], area="Receiving")
    rule, (first,) = write(lead)
    many(tech, 2, at=BEFORE - timedelta(minutes=10), area="Receiving")
    sweep_clock[0] = BEFORE
    with sweep_after_reading_clock(monkeypatch):
        sweep_clock[0] = AFTER
        eligible_today = many(tech, 2, at=AFTER, area="Receiving")
        decide(lead, first)
    # A job that deferred the changed group can validly reach it in the next sweep.
    trends.count_trends()
    return Trend.objects.get(rule=rule, decision=""), eligible_today


@pytest.mark.django_db(transaction=True)
def test_successor_in_one_day_window_counts_only_records_from_its_laboratory_day(
    midnight_successor,
):
    trend, eligible = midnight_successor
    actual = list(trends.counted_records(trend).values_list("raised_at", flat=True))
    reached_day = trend.reached_at.astimezone(ZONE).date()
    record_days = {at.astimezone(ZONE).date() for at in actual}
    assert (trend.counted_from, record_days) == (reached_day, {reached_day}), (
        f"Reached {reached_day}; first day {trend.counted_from}; records {sorted(record_days)}"
    )
    assert set(trends.counted_records(trend)) == set(eligible)


@pytest.mark.django_db(transaction=True)
def test_offered_problem_names_one_day_for_a_one_day_successor(midnight_successor, lead, client):
    trend, _ = midnight_successor
    client.force_login(lead)
    page = client.get(reverse("nonconformance:trend-capa", args=[trend.pk]))
    problem = page.context["form"]["problem"].value()
    assert f"from {trend.counted_from} to {trend.counted_from}" in problem, problem


@pytest.mark.django_db(transaction=True)
def test_job_never_attributes_yesterdays_count_to_todays_rule_revision(
    lead, tech, sweep_clock, monkeypatch
):
    rule, _ = write(lead, threshold=3)
    many(tech, 2, at=BEFORE - timedelta(minutes=2), area="Receiving")
    sweep_clock[0] = BEFORE
    with sweep_after_reading_clock(monkeypatch):
        sweep_clock[0] = AFTER
        updated, on_save = change(lead, rule, name="Revised receiving check", threshold=2)
        assert on_save == []
    snapshots = list(
        Trend.objects.filter(
            rule=rule, rule_revision=updated.revision, reached_at__lt=AFTER
        ).values_list("rule_name", "threshold", "counted_from")
    )
    assert snapshots == [], f"Revision 2 attributed to before its adoption: {snapshots}"


def test_decision_on_another_rule_leaves_the_counting_moment_alone(tech, lead, sweep_clock):
    many(tech, 2, at=sweep_clock[0], area="Receiving")
    _, (first,) = write(lead)
    other, _ = write(lead, "Second rule", threshold=3)
    many(tech, 1, at=BEFORE - timedelta(seconds=30), area="Receiving")
    sweep_clock[0] = AFTER
    decide(lead, first)
    assert trends.count_trends(now=BEFORE)["trends"] == 1
    second = Trend.objects.get(rule=other)
    assert second.group_key == first.group_key
    assert second.reached_at == BEFORE
    assert second.counted_from == BEFORE.date()


def test_equivalent_existing_areas_keep_one_waiting_group_and_job_revision(lead, tech, sweep_clock):
    now = sweep_clock[0]
    original = many(tech, 2, area="Ａnnex  West", at=now - timedelta(minutes=3))
    rule, (first,) = write(lead)
    extra = many(tech, 2, area="Annex West", at=now - timedelta(minutes=2))
    updated, reached = change(lead, rule, name="Receiving procedure")
    assert reached == []
    assert trends.count_trends()["trends"] == 0
    decide(lead, first)
    assert trends.count_trends()["trends"] == 1
    second = Trend.objects.select_related("rule").get(rule=rule, decision="")
    assert second.rule_revision == updated.revision == 2 and not second.rule_changed
    assert second.group_key == first.group_key
    assert first.group_area == original[0].area
    assert second.group_area == extra[0].area
    assert set(trends.counted_records(first)) == set(original)
    assert set(trends.counted_records(second)) == set(extra)
    retire(lead, updated)
    for frozen, revision in ((first, 1), (second, 2)):
        frozen.refresh_from_db()
        assert frozen.rule.is_retired and frozen.rule_changed
        assert frozen.rule_revision == revision


def test_capa_prefill_uses_laboratory_zone_while_another_zone_is_active(
    lead, tech, client, sweep_clock
):
    sweep_clock[0] = BEFORE
    many(tech, 2, area="Receiving", at=BEFORE)
    client.force_login(lead)
    with timezone.override("Pacific/Kiritimati"):
        _, (trend,) = write(lead)
        form = client.get(reverse("nonconformance:trend-capa", args=[trend.pk])).context["form"]
    assert f"from {BEFORE.date()} to {BEFORE.date()}" in form["problem"].value()


def test_supported_rule_saves_maintain_the_unique_key_and_retired_name_can_be_reused(lead):
    # Adopted in round 2: the stored comparison key was removed; the service compares the names
    # of the rules in use as they stand, so every writer of a name is covered.
    original, _ = write(lead, name="Night work")
    original.name = "Ｓtraße  checks"
    original.save(update_fields=["name"])
    with pytest.raises(ValidationError, match=trends.NAME_IN_USE):
        write(lead, name="STRASSE CHECKS")
    change(lead, original, name="Evening checks")
    renewed, _ = write(lead, name="STRASSE CHECKS")
    with pytest.raises(ValidationError, match=trends.NAME_IN_USE):
        write(lead, name="evening  CHECKS")
    retire(lead, renewed)
    assert write(lead, name="Straße checks")[0].name == "Straße checks"
    assert not admin.site.is_registered(TrendRule)


@pytest.mark.parametrize("writer", ["queryset-update", "bulk-update", "save-fields-iterator"])
def test_supported_orm_rename_keeps_name_and_comparison_key_together(lead, writer):
    rule, _ = write(lead, name="First shift")
    rule.name = "Evening checks"
    try:
        with transaction.atomic():
            if writer == "queryset-update":
                TrendRule.objects.filter(pk=rule.pk).update(name=rule.name)
            elif writer == "bulk-update":
                TrendRule.objects.bulk_update([rule], ["name"])
            else:
                rule.save(update_fields=iter(["name"]))
    except DatabaseError:
        rule.refresh_from_db()
        assert rule.name == "First shift"
        return
    rule.refresh_from_db()
    assert rule.name == "Evening checks"
    with pytest.raises(ValidationError, match=trends.NAME_IN_USE):
        write(lead, name="EVENING CHECKS")
    # Adopted in round 2: the old name is free again (no stored key keeps it).
    assert write(lead, name="First shift")[0].name == "First shift"


def test_an_orm_rename_cannot_leave_two_active_rules_with_the_same_visible_name(lead):
    first, _ = write(lead, name="Day shift")
    try:
        with transaction.atomic():
            TrendRule.objects.filter(pk=first.pk).update(name="Night shift")
    except DatabaseError:
        return
    try:
        write(lead, name="Night shift")
    except ValidationError:
        pass
    active = TrendRule.objects.filter(retired_at__isnull=True, name="Night shift").count()
    assert active == 1, f"{active} active rules named Night shift"


def test_rule_bulk_creation_derives_keys_for_distinct_valid_names(lead):
    rules = [
        TrendRule(
            name=name, sources=[], grouping="all", period_days=7, threshold=2, created_by=lead
        )
        for name in ("North receiving", "South receiving")
    ]
    TrendRule.objects.bulk_create(rules)
    assert set(TrendRule.objects.values_list("name", flat=True)) == {rule.name for rule in rules}
    with pytest.raises(ValidationError, match=trends.NAME_IN_USE):
        write(lead, name="NORTH  receiving")


@pytest.mark.parametrize("collision", ["any-rule", "numbered-label"])
def test_rule_filter_keeps_every_final_label_distinguishable(lead, collision, sweep_clock):
    if collision == "any-rule":
        write(lead, name="Any rule")
    else:
        for _ in range(2):
            rule, _ = write(lead, name="Receiving")
            retire(lead, rule)
        day = sweep_clock[0].date()
        write(lead, name=f"Receiving (written {day}, retired {day}) (1)")
    choices = list(TrendFilter().fields["rule"].choices)
    labels = [label for _, label in choices]
    duplicates = sorted({label for label in labels if labels.count(label) > 1})
    assert not duplicates, f"Different Rule options share the visible label {duplicates}"


def test_partial_save_with_a_field_iterator_persists_the_threshold(lead):
    rule, _ = write(lead, threshold=3)
    rule.threshold = 4
    rule.save(update_fields=iter(["threshold"]))
    rule.refresh_from_db()
    assert rule.threshold == 4, f"The successful partial save kept threshold {rule.threshold}"


def test_new_rule_can_be_validated_before_its_first_save(lead):
    rule = TrendRule(
        name="Receiving annex",
        sources=[],
        grouping="area",
        period_days=7,
        threshold=2,
        created_by=lead,
    )
    rule.full_clean()
    rule.save()
    assert TrendRule.objects.get(pk=rule.pk).name == compared("Receiving annex").capitalize()
