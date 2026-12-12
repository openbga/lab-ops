"""PostgreSQL regression cases for the retained count, bulk writers and the release upgrade."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from nonconformance import trends
from nonconformance.models import Trend, TrendCount, TrendRule, compared
from nonconformance.tests.test_trends import make_rule, many

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("module_on")]


def parent(rule, actor, count=2):
    now = timezone.now()
    trend = Trend.objects.create(
        rule=rule,
        rule_name=rule.name,
        grouping=rule.grouping,
        sources=rule.sources,
        period_days=rule.period_days,
        threshold=rule.threshold,
        group_key="",
        reached_at=now,
        counted_from=timezone.localdate(now),
        count=count,
        raised_by=actor,
    )
    trend.number = f"TRD-{trend.pk:06d}"
    trend.save(update_fields=["number"])
    return trend


def member(trend, record):
    return TrendCount(trend=trend, rule_id=trend.rule_id, nonconformance=record)


def test_one_bulk_write_can_fill_two_snapshots_in_separate_batches(lead, tech):
    first, second = many(tech, 2, at=timezone.now())
    rules = [make_rule(lead, name=name, threshold=2, period_days=1) for name in ("North", "South")]
    with transaction.atomic():
        a, b = [parent(rule, lead) for rule in rules]
        TrendCount.objects.bulk_create(
            [member(a, first), member(b, first), member(a, second), member(b, second)], batch_size=2
        )
    assert set(trends.counted_records(a)) == set(trends.counted_records(b)) == {first, second}


def test_invalid_later_row_rolls_back_bulk_insert_and_its_parent(lead, tech):
    records = many(tech, 3, at=timezone.now())
    rule = make_rule(lead, threshold=2, period_days=1)
    with pytest.raises(DatabaseError), transaction.atomic():
        trend = parent(rule, lead)
        TrendCount.objects.bulk_create([member(trend, nc) for nc in records], batch_size=2)
    assert not Trend.objects.filter(rule=rule).exists()
    assert not TrendCount.objects.filter(rule=rule).exists()


def test_decision_keeps_the_record_list_that_was_visible_at_decision(lead, tech):
    first, second = many(tech, 2, at=timezone.now())
    rule = make_rule(lead, threshold=2, period_days=1)
    # A complete snapshot must be visible at commit, or the decision/late addition must refuse.
    try:
        with transaction.atomic():
            trend = parent(rule, lead)
            member(trend, first).save()
    except DatabaseError:
        return
    before = list(trends.counted_records(trend).values_list("pk", flat=True))
    try:
        trends.record_no_capa(actor=lead, trend=trend, expected_revision=1, note="Each corrected.")
        member(trend, second).save()
    except DatabaseError, ValidationError:
        return
    after = list(trends.counted_records(trend).values_list("pk", flat=True))
    assert before == after, f"The decided list grew from {len(before)} to {len(after)} records"


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ"])
def test_two_membership_writers_respect_the_parent_count(lead, tech, isolation):
    first, second, third = many(tech, 3, at=timezone.now())
    rule = make_rule(lead, threshold=2, period_days=1)
    try:
        with transaction.atomic():
            trend = parent(rule, lead)
            member(trend, first).save()
    except DatabaseError:
        return  # A complete snapshot required at commit also prevents the competing additions.

    ready, release = Event(), Event()

    def competing_writer():
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL " + isolation)
                assert TrendCount.objects.filter(trend=trend).count() == 1
                ready.set()
                assert release.wait(15)
                try:
                    with transaction.atomic():
                        member(trend, third).save()
                except DatabaseError:
                    pass  # One competing writer may be refused.
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(competing_writer)
        try:
            assert ready.wait(15)
            member(trend, second).save()
        finally:
            release.set()
        future.result(timeout=15)
    kept = TrendCount.objects.filter(trend=trend).count()
    assert kept <= trend.count, (
        f"{isolation}: {kept} different records for a stored count of {trend.count}"
    )


def test_released_schema_upgrades_existing_areas_before_first_rule_is_written(lead, tech):
    previous = [("nonconformance", "0008_capa_planned_check")]
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        apps = MigrationExecutor(connection).migrate(previous).apps
        PreviousRecord = apps.get_model("nonconformance", "Nonconformance")
        assert TrendRule._meta.db_table not in connection.introspection.table_names()
        # Written straight to the table: the older schema has no recurrence watch tables, which
        # the services now read.
        first, second = (
            PreviousRecord.objects.create(
                title="Synthetic record title",
                description="Synthetic description.",
                source="internal",
                severity="minor",
                area=area,
                raised_by_id=tech.pk,
            )
            for area in ("Ｒeceiving   East", "receiving east")
        )
        for record in (first, second):
            record.number = f"NC-{record.pk:06d}"
            record.save(update_fields=["number"])
    finally:
        MigrationExecutor(connection).migrate(latest)
    rule, (trend,) = trends.create_rule(
        actor=lead, name="Ｒeception rule", grouping="area", sources=[], period_days=1, threshold=2
    )
    rule.refresh_from_db()
    assert compared(rule.name) == compared("Reception rule")
    assert trend.rule_revision == 1 and trend.group_area == first.area
    assert {record.pk for record in trends.counted_records(trend)} == {first.pk, second.pk}
