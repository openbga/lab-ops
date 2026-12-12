"""The cases next to each finding of the third review of trend rules that changed the code (the
reviewer's own tests, with the documented limits as strict xfails, are in
test_review_trends_round3_*.py): a rule is first counted at the moment it was written, a group is
shown as written wherever a trend is named, and the Rule filter compares labels as a browser shows
them. All data is synthetic."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from nonconformance import trends
from nonconformance.models import Trend
from nonconformance.tests.test_trends import REASON, make_rule, many, new_rule
from nonconformance.trend_forms import ANY_RULE, rule_choices

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def on(module_on):
    return module_on


def test_a_new_rule_is_counted_at_the_moment_it_was_written(lead, tech):
    many(tech, 3, area="Receiving", at=timezone.now() - timedelta(minutes=5))
    rule, (trend,) = new_rule(lead, sources=[], grouping="area", threshold=3)
    assert trend.reached_at == rule.created_at == rule.changed_at
    assert trend.counted_from == trends.period_start(
        timezone.localdate(rule.created_at, trends.laboratory_zone()), rule.period_days
    )


def test_a_changed_rule_is_counted_after_its_change(lead, tech):
    rule, _ = new_rule(lead, sources=[], grouping="all", threshold=3)
    many(tech, 2, at=timezone.now() - timedelta(minutes=5))
    rule, (trend,) = trends.change_rule(
        actor=lead,
        rule=rule,
        expected_revision=rule.revision,
        name=rule.name,
        period_days=rule.period_days,
        threshold=2,
        reason=REASON,
    )
    assert trend.reached_at == rule.changed_at >= rule.created_at
    assert trend.rule_revision == rule.revision == 2


def test_every_page_naming_a_trend_keeps_its_groups_spaces(lead, tech, client):
    area = "Receiving   West"
    many(tech, 2, area=area, at=timezone.now() - timedelta(minutes=5))
    _, (trend,) = new_rule(lead, sources=[], grouping="area", threshold=2)
    client.force_login(lead)
    verbatim = f'<span class="vr-verbatim">{area}</span>'
    for route in ("trend-detail", "trend-capa", "trend-decision"):
        page = client.get(reverse(f"nonconformance:{route}", args=[trend.pk]))
        assert verbatim in page.content.decode(), route
    capa = trends.open_capa(
        reason="Follow up on the repeated incidents.",
        actor=lead,
        trend=trend,
        expected_revision=1,
        title="Receiving",
        problem="Synthetic.",
    )
    page = client.get(reverse("nonconformance:capa-detail", args=[capa.pk]))
    assert verbatim in page.content.decode()
    listing = client.get(reverse("nonconformance:trend-list") + "?show=any")
    assert verbatim in listing.content.decode()


@pytest.mark.parametrize("name", ["Any  rule", "Any\trule", " Any rule "])
def test_a_name_that_shows_like_the_any_choice_is_numbered(lead, name):
    rule = make_rule(lead, name=name)
    labels = dict(rule_choices())
    assert labels[str(rule.pk)] == f"{ANY_RULE} (1)"


def test_names_alike_once_shown_are_numbered(lead):
    first = make_rule(lead, name="Night  checks")
    trends.retire_rule(actor=lead, rule=first, expected_revision=first.revision, reason=REASON)
    second = make_rule(lead, name="Night checks")
    trends.retire_rule(actor=lead, rule=second, expected_revision=second.revision, reason=REASON)
    labels = dict(rule_choices())
    assert len({labels[str(first.pk)], labels[str(second.pk)]}) == 2
    assert labels[str(first.pk)].startswith("Night checks (written")
    assert not Trend.objects.exists()


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("Freezer  intake", "Freezer  intake"),
        ("Any rule", "Any rule"),
        ("Any \t\n rule", f"{ANY_RULE} (1)"),
        (" Any rule", " Any rule"),
    ],
)
def test_labels_collapse_only_the_spaces_a_browser_collapses(lead, name, label):
    """Round 4: a browser collapses ASCII whitespace in an option, not a no-break or an em
    space."""
    rule = make_rule(lead, name=name)
    assert dict(rule_choices())[str(rule.pk)] == label
