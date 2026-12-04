"""Confirmation of a new rule's stored creation time, its first count and retirement totals."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from zoneinfo import ZoneInfo

import pytest
from django.db import connections, transaction
from django.db.models.signals import post_save
from django.utils import timezone

from core.models import AuditEvent
from jobs import actor as job_actor
from jobs.models import Notice
from nonconformance import trends
from nonconformance.models import Trend, TrendCount, TrendRule
from nonconformance.tests.test_review_trends_round2 import retire, write
from nonconformance.tests.test_trends import make_rule, nc

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("module_on")]
ZONE = ZoneInfo("America/New_York")


def test_first_count_uses_the_written_instant_and_the_whole_laboratory_period(
    lead, tech, settings, monkeypatch
):
    settings.TIME_ZONE = ZONE.key
    written = datetime(2026, 11, 2, 0, 0, tzinfo=ZONE)
    first = written - timedelta(days=2)  # This three-day window spans the autumn clock change.
    tick = timedelta(microseconds=1)
    now = [written]
    monkeypatch.setattr(timezone, "now", lambda: now[0])
    nc(tech, at=first - tick, area="Receiving")
    oldest = nc(tech, at=first, area="Receiving")
    latest = nc(tech, at=written, area="Receiving")
    nc(tech, at=written + tick, area="Receiving")

    def time_passes_after_insertion(sender, instance, created, **kwargs):
        if created:
            now[0] = written + timedelta(seconds=5)

    post_save.connect(time_passes_after_insertion, sender=TrendRule)
    try:
        with timezone.override("Pacific/Honolulu"):
            rule, (trend,) = write(lead, days=3)
    finally:
        post_save.disconnect(time_passes_after_insertion, sender=TrendRule)

    rule.refresh_from_db()
    trend.refresh_from_db()
    assert trend.reached_at == rule.created_at == rule.changed_at == written
    assert trend.counted_from == first.date() < rule.created_at.astimezone(ZONE).date()
    assert set(trends.counted_records(trend)) == {oldest, latest}
    assert trends.count_trends(now=written - tick) == {"rules": 0, "trends": 0, "busy": 1}
    assert trends.count_trends(now=written) == {"rules": 1, "trends": 0, "busy": 0}


@pytest.mark.parametrize("commit", [False, True], ids=["roll-back", "commit"])
def test_other_connection_sees_the_completed_rule_and_its_first_count_together(
    lead, lead2, tech, commit
):
    now = timezone.now() - timedelta(seconds=1)
    records = [nc(tech, at=now, area="Receiving") for _ in range(2)]
    name = "Receiving check"

    def visible_state():
        try:
            return (
                list(TrendRule.objects.filter(name=name).values_list("created_at", "changed_at")),
                list(Trend.objects.filter(rule__name=name).values_list("reached_at", flat=True)),
                set(
                    TrendCount.objects.filter(rule__name=name).values_list(
                        "nonconformance_id", flat=True
                    )
                ),
                set(
                    AuditEvent.objects.filter(
                        action__in=["trend_rule.created", "trend.reached"]
                    ).values_list("action", flat=True)
                ),
                Notice.objects.filter(topic=trends.TOPIC, recipient=lead2).count(),
            )
        finally:
            connections.close_all()

    empty = ([], [], set(), set(), 0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            rule, (trend,) = write(lead, name=name, days=7)
            assert pool.submit(visible_state).result(timeout=15) == empty
            transaction.set_rollback(not commit)
        if not commit:
            assert pool.submit(visible_state).result(timeout=15) == empty
            rule, (trend,) = write(lead, name=name, days=7)
        assert pool.submit(visible_state).result(timeout=15) == (
            [(rule.created_at, rule.created_at)],
            [rule.created_at],
            {record.pk for record in records},
            {"trend_rule.created", "trend.reached"},
            1,
        )
    assert trend.rule_revision == rule.revision == 1


def test_a_retired_rule_drops_out_while_the_same_sweep_counts_the_other_rule(
    lead, tech, monkeypatch
):
    started = datetime(2026, 11, 12, 12, 0, tzinfo=ZONE)
    now = [started - timedelta(hours=2)]
    monkeypatch.setattr(timezone, "now", lambda: now[0])
    removed, _ = write(lead, name="Earlier procedure", days=7)
    remaining, _ = write(lead, name="Continuing procedure", days=7)
    nc(tech, at=now[0], area="Intake")
    nc(tech, at=now[0], area="Intake")
    original_account = job_actor.system_account
    original_account()
    listed, release = Event(), Event()

    def pause_after_rule_list(*args, **kwargs):
        listed.set()
        assert release.wait(15)
        return original_account(*args, **kwargs)

    def run():
        try:
            return trends.count_trends()
        finally:
            connections.close_all()

    now[0] = started
    monkeypatch.setattr(job_actor, "system_account", pause_after_rule_list)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(run)
        try:
            assert listed.wait(15)
            now[0] += timedelta(seconds=1)
            retire(lead, removed)
        finally:
            release.set()
        assert result.result(timeout=15) == {"rules": 1, "trends": 1, "busy": 0}
    assert list(Trend.objects.values_list("rule_id", "reached_at")) == [(remaining.pk, started)]
    assert trends.count_trends() == {"rules": 1, "trends": 0, "busy": 0}


def test_first_job_uses_the_timestamp_supplied_by_an_import_when_it_has_one(
    lead, tech, monkeypatch
):
    run = datetime(2026, 11, 12, 12, 0, tzinfo=ZONE)
    written = run + timedelta(seconds=1)
    monkeypatch.setattr(timezone, "now", lambda: written)
    for _ in range(2):
        nc(tech, at=run, area="Intake")
    plain = make_rule(lead, name="Imported without timestamp", threshold=2)
    dated = make_rule(lead, name="Imported with timestamp", threshold=2, changed_at=written)
    assert plain.changed_at is None
    assert trends.count_trends(now=run) == {"rules": 1, "trends": 1, "busy": 1}
    assert list(Trend.objects.values_list("rule_id", "reached_at")) == [(plain.pk, run)]
    assert trends.count_trends(now=written) == {"rules": 2, "trends": 1, "busy": 0}
    assert Trend.objects.get(rule=dated).reached_at == written
