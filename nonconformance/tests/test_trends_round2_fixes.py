"""The cases next to each finding of the second review of trend rules (the reviewer's own tests
are in test_review_trends_round2*.py): a scheduled run counts as of its clock (a decision or a
rule change after it waits for the next run), a trend commits with exactly its records, names are
compared under a lock by every writer, and the Rule filter's labels all read differently. All data
is synthetic."""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connections, transaction
from django.utils import timezone

from nonconformance import trends
from nonconformance.models import Trend, TrendCount, TrendRule
from nonconformance.tests.test_trends import NOW, REASON, count, make_rule, many, new_rule
from nonconformance.trend_forms import ANY_RULE, TrendFilter, rule_choices

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def on(module_on):
    return module_on


def at(moment):
    """Run a service as if it were `moment`."""
    from unittest import mock

    return mock.patch("django.utils.timezone.now", return_value=moment)


# ------------------------------------------------------------------------------ the run's clock


def test_a_run_counts_a_rule_changed_before_its_clock_and_leaves_one_changed_after(lead, tech):
    many(tech, 2, at=NOW - timedelta(hours=2))
    with at(NOW - timedelta(hours=1)):
        before, _ = new_rule(lead, name="Before", sources=[], grouping="all", threshold=3)
    with at(NOW + timedelta(minutes=1)):  # after the run read its clock
        after, _ = new_rule(lead, name="After", sources=[], grouping="all", threshold=3)
    many(tech, 1, at=NOW - timedelta(minutes=30))
    result = trends.count_trends(now=NOW)
    assert (result["rules"], result["busy"], result["trends"]) == (1, 1, 1)
    assert Trend.objects.filter(rule=before).count() == 1
    assert not Trend.objects.filter(rule=after).exists()
    later = trends.count_trends(now=NOW + timedelta(minutes=2))
    assert later["busy"] == 0 and Trend.objects.filter(rule=after).count() == 1


def test_a_change_after_the_runs_clock_is_not_counted_as_it_stood_before(lead, tech):
    many(tech, 2, at=NOW - timedelta(hours=2))
    with at(NOW - timedelta(hours=1)):
        rule, reached = new_rule(lead, sources=[], grouping="all", threshold=3)
    assert reached == []
    with at(NOW + timedelta(minutes=1)):
        rule, reached = trends.change_rule(
            actor=lead,
            rule=rule,
            expected_revision=rule.revision,
            name=rule.name,
            period_days=rule.period_days,
            threshold=2,
            reason=REASON,
        )
    (by_change,) = reached
    assert trends.count_trends(now=NOW)["trends"] == 0
    assert list(Trend.objects.filter(rule=rule)) == [by_change]
    assert by_change.rule_revision == 2 and by_change.reached_at == NOW + timedelta(minutes=1)


def test_a_one_day_successor_waits_for_the_next_run_and_counts_its_own_day(lead, tech, settings):
    zone = timezone.get_default_timezone()
    evening = datetime(2026, 11, 3, 23, 59, 55, tzinfo=zone)
    rule = make_rule(lead, period_days=1, threshold=2)
    many(tech, 2, at=evening - timedelta(hours=2))
    (first,) = count(rule, lead, now=evening - timedelta(hours=1))
    many(tech, 2, at=evening - timedelta(minutes=30))  # held by the waiting trend
    after_midnight = evening + timedelta(seconds=10)
    with at(after_midnight):
        trends.record_no_capa(actor=lead, trend=first, expected_revision=1, note="Corrected.")
    assert trends.count_trends(now=evening)["trends"] == 0  # the run began before the decision
    many(tech, 2, at=after_midnight + timedelta(seconds=5))
    trends.count_trends(now=after_midnight + timedelta(minutes=1))
    second = Trend.objects.exclude(pk=first.pk).get(rule=rule)
    assert (
        second.counted_from == after_midnight.date() == timezone.localdate(second.reached_at, zone)
    )
    assert {r.raised_at.astimezone(zone).date() for r in trends.counted_records(second)} == {
        after_midnight.date()
    }


# ------------------------------------------------------------------------------ complete trends


@pytest.mark.django_db(transaction=True)
def test_a_trend_commits_only_with_exactly_its_records(lead, tech):
    rule = make_rule(lead, threshold=2)
    first, second = many(tech, 2, at=timezone.now())

    def trend(count):
        return Trend.objects.create(
            rule=rule,
            rule_name=rule.name,
            grouping=rule.grouping,
            period_days=rule.period_days,
            threshold=rule.threshold,
            counted_from=timezone.localdate(),
            reached_at=timezone.now(),
            count=count,
            raised_by=lead,
        )

    with pytest.raises(DatabaseError), transaction.atomic():
        partial = trend(2)
        TrendCount.objects.create(trend=partial, rule=rule, nonconformance=first)
    with pytest.raises(DatabaseError), transaction.atomic():
        trend(1)
    with transaction.atomic():
        whole = trend(2)
        TrendCount.objects.bulk_create(
            [TrendCount(trend=whole, rule=rule, nonconformance=nc) for nc in (first, second)]
        )
    assert TrendCount.objects.filter(trend=whole).count() == 2
    third = many(tech, 1, at=timezone.now())[0]
    with pytest.raises(DatabaseError), transaction.atomic():
        TrendCount.objects.create(trend=whole, rule=rule, nonconformance=third)


@pytest.mark.django_db(transaction=True)
def test_the_job_and_the_seed_commit_complete_trends(lead, tech):
    rule = make_rule(lead, threshold=3)
    many(tech, 4, at=timezone.now() - timedelta(minutes=5))
    assert trends.count_trends()["trends"] == 1
    (reached,) = Trend.objects.filter(rule=rule)
    assert TrendCount.objects.filter(trend=reached).count() == reached.count == 4


# ------------------------------------------------------------------------------ names


@pytest.mark.django_db(transaction=True)
def test_two_saves_of_one_name_at_once_take_turns_and_the_second_is_refused(lead):
    entered, release = threading.Event(), threading.Event()
    outcome = {}

    def second():
        try:
            entered.wait(10)
            try:
                new_rule(lead, name="SAME  name")
            except ValidationError:
                outcome["second"] = "refused"
            else:
                outcome["second"] = "saved"
        finally:
            connections.close_all()

    thread = threading.Thread(target=second)
    thread.start()
    with transaction.atomic():
        new_rule(lead, name="Same name")
        entered.set()
        thread.join(1)  # the second save waits for the names' lock
        assert thread.is_alive()
        release.set()
    thread.join(10)
    assert outcome == {"second": "refused"}
    assert TrendRule.objects.filter(retired_at__isnull=True).count() == 1


def test_a_rename_through_the_orm_frees_the_old_name_and_takes_the_new(lead):
    rule, _ = new_rule(lead, name="Day shift")
    TrendRule.objects.filter(pk=rule.pk).update(name="Night shift")
    with pytest.raises(ValidationError):
        new_rule(lead, name="NIGHT SHIFT")
    assert new_rule(lead, name="Day shift")[0].name == "Day shift"


# ------------------------------------------------------------------------------ the Rule filter


def test_a_rule_named_like_the_any_choice_is_numbered(lead):
    rule = make_rule(lead, name=ANY_RULE)
    labels = dict(rule_choices())
    assert labels[str(rule.pk)] == f"{ANY_RULE} (1)"
    choices = [label for _, label in TrendFilter().fields["rule"].choices]
    assert len(choices) == len(set(choices))


def test_a_rule_named_like_a_numbered_label_reads_differently(lead):
    retired = []
    for _ in range(2):
        rule = make_rule(lead, name="Receiving")
        trends.retire_rule(actor=lead, rule=rule, expected_revision=rule.revision, reason=REASON)
        retired.append(rule)
    labels = dict(rule_choices())
    first = labels[str(retired[0].pk)]
    clash = make_rule(lead, name=first)
    labels = dict(rule_choices())
    assert len(set(labels.values())) == len(labels) == 3
    assert labels[str(clash.pk)] != first


def test_labels_alike_keep_their_numbers_in_the_order_rules_were_written(lead):
    old = make_rule(lead, name="Old", changed_at=datetime(2026, 1, 1, tzinfo=UTC))
    trends.retire_rule(actor=lead, rule=old, expected_revision=old.revision, reason=REASON)
    again = make_rule(lead, name="Old")
    trends.retire_rule(actor=lead, rule=again, expected_revision=again.revision, reason=REASON)
    labels = dict(rule_choices())
    assert labels[str(old.pk)].endswith("(1)") and labels[str(again.pk)].endswith("(2)")
