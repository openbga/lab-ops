"""The cases next to each finding of the first review of trend rules (the reviewer's own tests are
in test_review_trends_round1_*.py): counted records added to a waiting trend, the date of a trend
after a decision on another group, long areas and names, names compared in compatibility form,
the laboratory's zone for every reading, an area kept as written, a rule retired or changed after
its trend, and the Rule filter's labels. All data is synthetic."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from nonconformance import trends
from nonconformance.models import Trend, TrendCount, TrendRule
from nonconformance.tests.test_trends import NOW, REASON, count, make_rule, many, nc, new_rule
from nonconformance.trend_forms import TrendFilter, rule_choices

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def on(module_on):
    return module_on


# ------------------------------------------------------------------------------ counted records


def test_a_waiting_trend_takes_no_record_beyond_its_count(lead, tech):
    rule = make_rule(lead, threshold=2)
    many(tech, 2, at=NOW - timedelta(hours=2))
    (trend,) = count(rule, lead)
    late = nc(tech, at=NOW - timedelta(hours=1))
    with pytest.raises(DatabaseError), transaction.atomic():
        TrendCount.objects.create(trend=trend, rule=rule, nonconformance=late)
    assert TrendCount.objects.filter(trend=trend).count() == trend.count == 2


def test_a_counted_record_names_its_own_trends_rule_even_in_the_same_transaction(lead, tech):
    rule = make_rule(lead, threshold=2)
    other = make_rule(lead, name="Another synthetic rule", threshold=2)
    first, second = many(tech, 2, at=NOW - timedelta(hours=1))
    with pytest.raises(DatabaseError), transaction.atomic():
        trend = Trend.objects.create(
            rule=rule,
            rule_name=rule.name,
            grouping=rule.grouping,
            period_days=rule.period_days,
            threshold=rule.threshold,
            counted_from=NOW.date(),
            reached_at=NOW,
            count=2,
            raised_by=lead,
        )
        TrendCount.objects.create(trend=trend, rule=rule, nonconformance=first)
        TrendCount.objects.create(trend=trend, rule=other, nonconformance=second)


def test_a_large_trend_keeps_every_record_it_counted(lead, tech):
    rule = make_rule(lead, threshold=60)
    many(tech, 60, at=NOW - timedelta(hours=1))
    (trend,) = count(rule, lead)
    assert trend.count == 60 == TrendCount.objects.filter(trend=trend).count()


# ------------------------------------------------------------------------------ dates


def test_a_trend_is_not_dated_before_the_decision_on_its_groups_trend_before(lead, tech):
    """Round 2: a decision recorded after the count's clock still holds the group for that count;
    the next count, after the decision, reaches the next trend."""
    rule = make_rule(lead, grouping="area", threshold=2)
    many(tech, 2, area="Reception", at=NOW - timedelta(hours=3))
    (first,) = count(rule, lead, now=NOW - timedelta(hours=2))
    decided = NOW + timedelta(minutes=5)  # recorded after the job read its clock
    Trend.objects.filter(pk=first.pk).update(
        decision="no_capa", decision_note="Each corrected.", decided_by=lead, decided_at=decided
    )
    many(tech, 2, area="Reception", at=NOW - timedelta(hours=1))
    assert count(rule, lead) == []
    (second,) = count(rule, lead, now=decided + timedelta(minutes=1))
    assert second.reached_at > decided


def test_a_decision_on_another_group_does_not_move_a_trends_date(lead, tech):
    rule = make_rule(lead, grouping="area", threshold=2)
    many(tech, 2, area="Reception", at=NOW - timedelta(hours=3))
    (first,) = count(rule, lead, now=NOW - timedelta(hours=2))
    Trend.objects.filter(pk=first.pk).update(
        decision="no_capa",
        decision_note="Each corrected.",
        decided_by=lead,
        decided_at=NOW + timedelta(hours=1),
    )
    many(tech, 2, area="Storage", at=NOW - timedelta(hours=1))
    (second,) = count(rule, lead)
    assert (second.group_area, second.reached_at) == ("Storage", NOW)


def test_the_period_and_the_problem_statement_use_the_laboratorys_days_under_another_zone(
    lead, tech, client, settings
):
    rule = make_rule(lead, period_days=1, threshold=2)
    zone = timezone.get_default_timezone()
    midnight = NOW.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    many(tech, 2, at=midnight + timedelta(minutes=1))
    with timezone.override("Pacific/Kiritimati"):  # already the next day there
        (trend,) = count(rule, lead)
        assert trend.counted_from == midnight.date()
    client.force_login(lead)
    page = client.get(f"/quality/trends/{trend.pk}/capa/new/")
    problem = page.context["form"].initial["problem"]
    assert f"from {midnight.date():%Y-%m-%d} to {midnight.date():%Y-%m-%d}" in problem


# ------------------------------------------------------------------------------ text compared


def test_an_area_of_the_longest_length_that_expands_when_folded_is_counted(lead, tech):
    area = "ΐ" * 80  # each folds to three characters
    for grouping in ("area", "area_source"):
        rule = make_rule(lead, name=f"Long area {grouping}", grouping=grouping, threshold=2)
        many(tech, 2, area=area, at=NOW - timedelta(hours=1))
        (trend,) = count(rule, lead)
        assert trend.group_area == area and len(trend.group_key) > 200


def test_names_are_compared_in_compatibility_form_on_create_and_change(lead):
    new_rule(lead, name="Ofﬁce errors")  # the "ﬁ" ligature
    with pytest.raises(ValidationError):
        new_rule(lead, name="OFFICE ERRORS")
    rule, _ = new_rule(lead, name="Straße checks")
    with pytest.raises(ValidationError):
        trends.change_rule(
            actor=lead,
            rule=rule,
            expected_revision=rule.revision,
            name="Ofﬁce  Errors",
            period_days=rule.period_days,
            threshold=rule.threshold,
            reason=REASON,
        )
    with pytest.raises(ValidationError):
        new_rule(lead, name="STRASSE CHECKS")


def test_a_name_in_use_written_through_the_orm_is_compared_in_compatibility_form(lead):
    make_rule(lead, name="Straße checks")
    with pytest.raises(ValidationError):
        new_rule(lead, name="STRASSE  CHECKS")


def test_the_longest_name_that_expands_when_folded_is_compared(lead):
    rule, _ = new_rule(lead, name="ß" * 120)  # folds to 240 characters
    assert TrendRule.objects.get(pk=rule.pk).name == "ß" * 120
    new_rule(lead, name="ß" * 60)
    with pytest.raises(ValidationError):
        new_rule(lead, name="SS" * 60)  # 120 characters, the same name folded


def test_an_area_keeps_its_spacing_but_not_its_outer_spaces(lead, tech):
    rule = make_rule(lead, grouping="area", threshold=2)
    nc(tech, area="  Cold  Room  ", at=NOW - timedelta(hours=2))
    nc(tech, area="cold room", at=NOW - timedelta(hours=1))
    (trend,) = count(rule, lead)
    assert trend.group_area == "Cold  Room"


# ------------------------------------------------------------------------------ rule changed


def test_a_retired_rule_and_a_rule_changed_only_in_name_show_as_changed(lead, tech, client):
    rule = make_rule(lead, threshold=2)
    many(tech, 2, at=NOW - timedelta(hours=1))
    (trend,) = count(rule, lead)
    assert not Trend.objects.select_related("rule").get(pk=trend.pk).rule_changed
    trends.retire_rule(actor=lead, rule=rule, expected_revision=rule.revision, reason=REASON)
    assert Trend.objects.select_related("rule").get(pk=trend.pk).rule_changed
    client.force_login(lead)
    assert "has since been retired" in client.get(f"/quality/trends/{trend.pk}/").content.decode()


def test_a_trend_reached_after_a_change_keeps_that_revision(lead, tech):
    rule, _ = new_rule(lead, grouping="all", threshold=3)
    rule, _ = trends.change_rule(
        actor=lead,
        rule=rule,
        expected_revision=rule.revision,
        name=rule.name,
        period_days=rule.period_days,
        threshold=2,
        reason=REASON,
    )
    many(tech, 2, source="internal", at=timezone.now() - timedelta(minutes=5))
    (trend,) = count(rule, lead, now=timezone.now())
    assert trend.rule_revision == rule.revision == 2
    assert not Trend.objects.select_related("rule").get(pk=trend.pk).rule_changed


# ------------------------------------------------------------------------------ the Rule filter


def test_rule_choices_name_rules_in_use_and_date_retired_ones(lead):
    active = make_rule(lead, name="Repeated checks")
    old = make_rule(lead, name="Repeated checks old")
    trends.retire_rule(actor=lead, rule=old, expected_revision=old.revision, reason=REASON)
    labels = dict(rule_choices())
    day = timezone.localdate(timezone.now(), timezone.get_default_timezone())
    assert labels[str(active.pk)] == "Repeated checks"
    assert labels[str(old.pk)] == (
        f"Repeated checks old (written {day:%Y-%m-%d}, retired {day:%Y-%m-%d})"
    )


def test_rule_choices_number_labels_still_alike(lead):
    first = make_rule(lead, name="Same name")
    trends.retire_rule(actor=lead, rule=first, expected_revision=first.revision, reason=REASON)
    second = make_rule(lead, name="Same name")
    trends.retire_rule(actor=lead, rule=second, expected_revision=second.revision, reason=REASON)
    labels = dict(rule_choices())
    assert labels[str(first.pk)].endswith("(1)") and labels[str(second.pk)].endswith("(2)")
    assert len(set(labels.values())) == len(labels)


def test_the_rule_filter_takes_a_known_rule_only(lead):
    rule = make_rule(lead)
    assert TrendFilter({"rule": str(rule.pk)}).is_valid()
    assert not TrendFilter({"rule": str(rule.pk + 1000)}).is_valid()
    assert not TrendFilter({"rule": "abc"}).is_valid()
