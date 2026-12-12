"""Independent PostgreSQL regression checks for migration 0009 and the synthetic demonstration."""

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from time import monotonic, sleep

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from accounts.models import User
from core.models import AuditEvent
from jobs.models import Notice
from nonconformance import services, trends
from nonconformance.models import Nonconformance, Trend, TrendCount, TrendRule

pytestmark = pytest.mark.django_db

PREVIOUS = [("nonconformance", "0008_capa_planned_check")]
TABLES = {model._meta.db_table for model in (TrendRule, Trend, TrendCount)}


def raise_record(actor, title):
    return services.raise_nonconformance(
        actor=actor,
        title=title,
        description="Synthetic check of retained counts.",
        source="internal",
        severity="minor",
        area="Receiving",
    )


def record_on_older_schema(records, actor, title):
    """Use the historical fields before recurrence watches and laboratory assignments."""
    record = records.create(
        title=title,
        description="Synthetic check of retained counts.",
        source="internal",
        severity="minor",
        area="Receiving",
        raised_by_id=actor.pk,
    )
    record.number = f"NC-{record.pk:06d}"
    record.save(update_fields=["number"])
    return record


def create_rule(actor, name, threshold=2):
    return trends.create_rule(
        actor=actor, name=name, sources=[], grouping="all", period_days=7, threshold=threshold
    )


@pytest.fixture
def reached(lead, module_on):
    raise_record(lead, "First synthetic record")
    raise_record(lead, "Second synthetic record")
    _, (trend,) = create_rule(lead, "Receiving records")
    return trend


def migrate_previous():
    return MigrationExecutor(connection).migrate(PREVIOUS)


@pytest.mark.django_db(transaction=True)
def test_empty_reverse_and_forward_preserve_existing_quality_records(lead, module_on):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    original = raise_record(lead, "Stored before the upgrade")
    try:
        records = migrate_previous().apps.get_model("nonconformance", "Nonconformance").objects
        assert not TABLES.intersection(connection.introspection.table_names())
        assert records.get(pk=original.pk).number == original.number
        later = record_on_older_schema(records, lead, "Raised on the older schema")
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert TABLES <= set(connection.introspection.table_names())
    assert not TrendRule.objects.exists()
    _, (found,) = create_rule(lead, "After upgrade")
    assert set(trends.counted_records(found).values_list("pk", flat=True)) == {
        original.pk,
        later.pk,
    }


@pytest.mark.parametrize("retired", [False, True], ids=["active", "retired"])
@pytest.mark.django_db(transaction=True)
def test_reverse_refuses_even_an_unreached_rule(lead, module_on, retired):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    rule, reached = create_rule(lead, "Not reached")
    assert not reached
    if retired:
        trends.retire_rule(actor=lead, rule=rule, reason="Practice changed.", expected_revision=1)
    try:
        with pytest.raises(DatabaseError, match="0009 cannot be reversed"):
            migrate_previous()
        assert TABLES <= set(connection.introspection.table_names())
        assert TrendRule.objects.only("retired_at").get(pk=rule.pk).is_retired == retired
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db(transaction=True)
def test_reverse_keeps_first_rule_committed_while_rollback_waits(lead, module_on):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    backend = Future()

    def rollback():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid = cursor.fetchone()[0]

            def rendered(event, *args):
                # Build the historical app registry before timing the database lock.
                # This step grows with every unrelated migration in the project.
                if event == "render_success":
                    backend.set_result(pid)

            MigrationExecutor(connection, progress_callback=rendered).migrate(PREVIOUS)
        except Exception as exc:
            if not backend.done():
                backend.set_exception(exc)
            raise
        finally:
            connection.close()

    try:
        # 0012 also locks these tables on reversal. Race 0009 alone.
        state = MigrationExecutor(connection).migrate([("nonconformance", "0009_trends")])
        rules = state.apps.get_model("nonconformance", "TrendRule").objects
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                rule = rules.create(
                    name="First rule saved during rollback",
                    sources=[],
                    grouping="all",
                    period_days=7,
                    threshold=2,
                    created_by_id=lead.pk,
                )
                future = pool.submit(rollback)
                pid = backend.result(timeout=120)
                with connection.cursor() as cursor:
                    deadline = monotonic() + 15
                    while monotonic() < deadline:
                        cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                        if cursor.fetchone()[0]:
                            break
                        if future.done():
                            future.result()
                            pytest.fail("Reversal finished before the committing rule was visible.")
                        sleep(0.025)
                    else:
                        pytest.fail("The migration did not meet the pending rule transaction.")
            with pytest.raises(DatabaseError, match="0009 cannot be reversed"):
                future.result(timeout=20)
        remaining = TABLES.intersection(connection.introspection.table_names())
        assert remaining == TABLES, (
            "Reversal dropped the trend tables after the first rule committed"
        )
        assert rules.get(pk=rule.pk).name == rule.name
    finally:
        MigrationExecutor(connection).migrate(leaves)


def refuse_sql(statement, params, reason):
    with pytest.raises(DatabaseError, match=reason), transaction.atomic(), connection.cursor() as c:
        c.execute(statement, params)
        connection.check_constraints()


def test_raw_sql_preserves_rule_counted_facts_and_recorded_decision(reached, lead, lead2):
    rule = reached.rule
    for assignment, value in (
        ("sources", '["internal"]'),
        ("grouping", "area"),
        ("created_by_id", lead2.pk),
        # Adopted in round 3: a rule's first trend is now reached at the moment the rule was
        # written, so the value is moved a second to be a change.
        ("created_at", reached.reached_at + timedelta(seconds=1)),
    ):
        refuse_sql(
            f"UPDATE nonconformance_trendrule SET {assignment} = %s WHERE id = %s",
            [value, rule.pk],
            "fixed when it is written",
        )
    refuse_sql("DELETE FROM nonconformance_trendrule WHERE id = %s", [rule.pk], "cannot be deleted")
    trends.retire_rule(actor=lead, rule=rule, expected_revision=1, reason="Policy reviewed.")
    refuse_sql(
        "UPDATE nonconformance_trendrule SET name = %s WHERE id = %s",
        ["Another name", rule.pk],
        "retired trend rule cannot be changed",
    )
    for assignment in (
        "count = count + 1",
        "number = 'TRD-999999'",
        "rule_name = 'Different name'",
        "sources = '[\"other\"]'",
        "grouping = 'source'",
        "period_days = period_days + 1",
        "threshold = threshold + 1",
        "group_key = 'different key'",
        "group_area = 'Different area'",
        "group_source = 'other'",
        "counted_from = counted_from + 1",
        "reached_at = reached_at + interval '1 second'",
    ):
        refuse_sql(
            f"UPDATE nonconformance_trend SET {assignment} WHERE id = %s",
            [reached.pk],
            "What a trend counted cannot be changed",
        )
    refuse_sql(
        "UPDATE nonconformance_trend SET raised_by_id = %s WHERE id = %s",
        [lead2.pk, reached.pk],
        "What a trend counted cannot be changed",
    )
    refuse_sql("DELETE FROM nonconformance_trend WHERE id = %s", [reached.pk], "cannot be deleted")
    membership = reached.counted.first()
    refuse_sql(
        "UPDATE nonconformance_trendcount SET id = id WHERE id = %s",
        [membership.pk],
        "cannot be changed or removed",
    )
    refuse_sql(
        "DELETE FROM nonconformance_trendcount WHERE id = %s",
        [membership.pk],
        "cannot be changed or removed",
    )
    trends.record_no_capa(actor=lead, trend=reached, expected_revision=1, note="Handled locally.")
    refuse_sql(
        "UPDATE nonconformance_trend SET decision_note = 'Second decision' WHERE id = %s",
        [reached.pk],
        "CAPA decision is recorded once",
    )


INSERT_COUNT = """
    INSERT INTO nonconformance_trendcount (trend_id, rule_id, nonconformance_id)
    VALUES (%s, %s, %s)
"""


@pytest.mark.django_db(transaction=True)
def test_decided_trend_keeps_exactly_the_original_records(reached, lead):
    trends.record_no_capa(actor=lead, trend=reached, expected_revision=1, note="Handled locally.")
    late = raise_record(lead, "Raised after the decision")
    original = list(trends.counted_records(reached).values_list("pk", flat=True))
    assert len(original) == reached.count == 2
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(INSERT_COUNT, [reached.pk, reached.rule_id, late.pk])
    except DatabaseError:
        pass
    kept = list(trends.counted_records(reached).values_list("pk", flat=True))
    assert kept == original, f"Stored count {reached.count}, but {len(kept)} linked records"


@pytest.mark.django_db(transaction=True)
def test_a_count_entry_must_repeat_its_own_trends_rule(reached, lead):
    # At initial creation of a second snapshot there are two memberships for two distinct
    # records. An erroneous repeated rule on the first membership would count that record
    # twice under the actual rule and also reserve it against an unrelated rule.
    trends.record_no_capa(actor=lead, trend=reached, expected_revision=1, note="Handled locally.")
    other, _ = create_rule(lead, "Independent review rule", threshold=99)
    old = trends.counted_records(reached).first()
    new = raise_record(lead, "Raised for the following period")
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            second = Trend.objects.create(
                rule=reached.rule,
                rule_name=reached.rule_name,
                sources=reached.sources,
                grouping=reached.grouping,
                period_days=reached.period_days,
                threshold=reached.threshold,
                group_key=reached.group_key,
                counted_from=reached.counted_from,
                reached_at=new.raised_at,
                count=2,
                raised_by=lead,
            )
            second.number = f"TRD-{second.pk:06d}"
            second.save(update_fields=["number"])
            cursor.execute(INSERT_COUNT, [second.pk, other.pk, old.pk])
            cursor.execute(INSERT_COUNT, [second.pk, reached.rule_id, new.pk])
    except DatabaseError:
        pass
    counted = TrendCount.objects.filter(trend__rule=reached.rule, nonconformance=old).count()
    assert counted == 1, f"One nonconformance appears {counted} times under the same trend rule"


def demo_state():
    return {
        "rules": list(
            TrendRule.objects.order_by("name").values_list(
                "name", "sources", "grouping", "period_days", "threshold", "created_by__username"
            )
        ),
        "trends": list(
            Trend.objects.order_by("rule_name").values_list(
                "rule_name", "decision", "decision_note", "count", "decided_by__username"
            )
        ),
        "members": sorted(
            TrendCount.objects.values_list("trend__rule_name", "nonconformance__title")
        ),
        "audit": sorted(
            AuditEvent.objects.filter(action__startswith="trend").values_list("action", flat=True)
        ),
        "notice": sorted(
            Notice.objects.filter(topic=trends.TOPIC).values_list("recipient__username", "status")
        ),
    }


def test_seed_twice_then_reset_restores_the_four_demo_rules_and_their_history(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-review-demo-password")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "synthetic-review-separate-admin-password")
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    output = StringIO()
    assert not Nonconformance.objects.exists()
    call_command("seed_demo", stdout=output, verbosity=0)
    state = demo_state()
    assert [(r[0], r[4], r[5]) for r in state["rules"]] == [
        ("Complaints about delivering results", 2, "demo_supervisor"),
        ("Four or more nonconformances in two weeks", 4, "demo_supervisor"),
        ("Repeated complaint tickets", 2, "demo_supervisor"),
        ("Repeated problems in one area", 3, "demo_supervisor"),
    ]
    assert [(r[1], r[3]) for r in state["trends"]] == [("no_capa", 2), ("", 4), ("no_capa", 3)]
    assert state["trends"][0][2] and state["trends"][0][4] == "demo_supervisor"
    assert len(state["members"]) == 9
    assert state["audit"].count("trend.reached") == 3
    call_command("seed_demo", stdout=output, verbosity=0)
    assert demo_state() == state

    lead = User.objects.get(username="demo_supervisor")
    custom, _ = create_rule(lead, "Added by a visitor", threshold=99)
    trends.retire_rule(actor=lead, rule=custom, expected_revision=1, reason="Visitor's example.")
    waiting = Trend.objects.get(decision="")
    trends.record_no_capa(
        actor=lead, trend=waiting, expected_revision=1, note="Visitor's decision."
    )
    call_command("reset_demo", interactive=False, stdout=output, verbosity=0)
    assert demo_state() == state
    assert list(Trend.objects.order_by("number").values_list("number", "decision")) == [
        ("TRD-000001", "no_capa"),
        ("TRD-000002", ""),
        ("TRD-000003", "no_capa"),
    ]
