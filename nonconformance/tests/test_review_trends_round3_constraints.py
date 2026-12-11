"""The deferred completeness check at Django validation, fixture load and commit."""

from io import StringIO

import pytest
from django.core import serializers
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from nonconformance import trends
from nonconformance.models import Trend, TrendCount, TrendRule
from nonconformance.tests.test_review_trends_round2 import decide, write
from nonconformance.tests.test_review_trends_round2_storage import member, parent
from nonconformance.tests.test_trends import make_rule, many

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.usefixtures("module_on")
def test_django_check_rejects_an_incomplete_savepoint_then_accepts_the_complete_write(lead, tech):
    records = many(tech, 2, at=timezone.now())
    rule = make_rule(lead, threshold=2, period_days=1)
    with transaction.atomic():
        with pytest.raises(DatabaseError, match="exactly the records"), transaction.atomic():
            partial = parent(rule, lead)
            member(partial, records[0]).save()
            connection.check_constraints()
        assert not Trend.objects.filter(rule=rule).exists()
        connection.check_constraints()
        complete = parent(rule, lead)
        TrendCount.objects.bulk_create([member(complete, r) for r in records], batch_size=1)
        connection.check_constraints()
        decide(lead, complete)
        connection.check_constraints()
    assert set(trends.counted_records(complete)) == set(records)


@pytest.mark.usefixtures("module_on")
def test_constraint_checks_leave_the_next_foreground_count_deferred(lead, tech):
    records = many(tech, 2, at=timezone.now(), area="Intake")
    with transaction.atomic():
        connection.check_constraints()
        _, (first,) = write(lead)
        connection.check_constraints()
        _, (second,) = write(lead, "Second independent procedure")
        connection.check_constraints()
    for trend in [first, second]:
        assert set(trends.counted_records(trend)) == set(records)


@pytest.mark.usefixtures("module_on")
@pytest.mark.parametrize("complete", [True, False], ids=["complete", "missing-member"])
def test_django_fixture_loading_checks_the_whole_snapshot(lead, tech, tmp_path, complete):
    records = many(tech, 2, at=timezone.now(), area="Intake")
    rule = make_rule(lead, threshold=2, period_days=1)
    now = timezone.now()
    snapshot = Trend(
        pk=1001,
        number="TRD-001001",
        rule=rule,
        rule_revision=1,
        rule_name=rule.name,
        grouping=rule.grouping,
        period_days=1,
        threshold=2,
        reached_at=now,
        counted_from=timezone.localdate(now),
        count=2,
        raised_by=lead,
    )
    rows = [member(snapshot, r) for r in (records if complete else records[:1])]
    fixture = tmp_path / "synthetic-trends.json"
    fixture.write_text(serializers.serialize("json", [snapshot, *rows]))
    if complete:
        call_command("loaddata", str(fixture), verbosity=0)
        assert set(trends.counted_records(snapshot)) == set(records)
    else:
        with pytest.raises(DatabaseError, match="exactly the records"):
            call_command("loaddata", str(fixture), verbosity=0)
        assert not Trend.objects.exists() and not TrendCount.objects.exists()


def test_seed_commits_exact_members_and_never_reaches_before_the_rule_is_written(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-only-test-password")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "synthetic-test-administrator-password")
    call_command("seed_demo", stdout=StringIO(), verbosity=0)
    rows = list(Trend.objects.select_related("rule"))
    assert len(rows) == 3 and TrendRule.objects.count() == 4
    for item in rows:
        assert item.counted.count() == item.count
    too_early = [
        (item.number, (item.rule.created_at - item.reached_at).microseconds)
        for item in rows
        if item.reached_at < item.rule.created_at
    ]
    assert not too_early, (
        f"Seeded trends reached before their rule was written (microseconds): {too_early}"
    )
