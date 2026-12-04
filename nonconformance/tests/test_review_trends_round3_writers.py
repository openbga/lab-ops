"""Independent PostgreSQL connections for the name lock, its clock and competing writers."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction
from django.utils import timezone

from nonconformance import trends
from nonconformance.models import TrendRule, compared
from nonconformance.tests.test_review_trends_round2 import (
    AFTER,
    BEFORE,
    ZONE,
    change,
    retire,
    write,
)
from nonconformance.tests.test_trends import make_rule, many

ISOLATION_LIMIT = (
    "Documented limit (round 3 of the review): the names' lock decides for services at "
    "PostgreSQL's default READ COMMITTED isolation, as the application runs "
    "(docs/architecture.md, trend rules)."
)
OUTSIDE_WRITER_LIMIT = (
    "Documented limit (round 3 of the review): a rule written outside the services at the same "
    "moment does not take the names' lock (docs/architecture.md, trend rules)."
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("module_on")]


def background(pool, callback):
    ids = Queue()

    def run():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                ids.put(cursor.fetchone()[0])
            return callback()
        finally:
            connections.close_all()

    return pool.submit(run), ids.get(timeout=15)


def wait_for_database_lock(pid):
    deadline = monotonic() + 12
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
            if cursor.fetchone()[0]:
                return
            sleep(0.02)
    pytest.fail("The test writers did not meet at a PostgreSQL lock.")


def accepted(action):
    try:
        action()
    except ValidationError as error:
        assert trends.NAME_IN_USE in error.messages
        return False
    return True


def test_create_counts_the_laboratory_day_when_its_name_lock_is_granted(
    lead, lead2, tech, settings, monkeypatch
):
    settings.TIME_ZONE = ZONE.key
    moment = [BEFORE]
    monkeypatch.setattr(timezone, "now", lambda: moment[0])
    many(tech, 2, at=BEFORE, area="Receiving")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            write(lead, "Another active rule", threshold=999)
            pending, pid = background(pool, lambda: write(lead2, "Receiving procedure"))
            wait_for_database_lock(pid)
            moment[0] = AFTER
            todays = many(tech, 2, at=AFTER, area="Receiving")
        rule, (trend,) = pending.result(timeout=15)
    assert trend.reached_at >= rule.created_at, (
        f"Trend reached {trend.reached_at.isoformat()} "
        f"for a rule written {rule.created_at.isoformat()}; "
        f"first counted day {trend.counted_from} instead of {AFTER.date()}"
    )
    assert set(trends.counted_records(trend)) == set(todays)


@pytest.mark.parametrize("action", ["create", "change"])
@pytest.mark.parametrize(
    "isolation",
    [
        "READ COMMITTED",
        pytest.param(
            "REPEATABLE READ",
            marks=pytest.mark.xfail(
                strict=True,
                reason=ISOLATION_LIMIT,
            ),
        ),
    ],
)
def test_two_service_writers_cannot_claim_the_same_active_name(lead, lead2, action, isolation):
    existing, _ = write(lead2, "Afternoon")

    def contender():
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL " + isolation)
            if action == "create":
                return accepted(lambda: write(lead2, "STRASSE"))
            return accepted(lambda: change(lead2, existing, name="STRASSE"))

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            write(lead, "Straße")
            pending, pid = background(pool, contender)
            wait_for_database_lock(pid)
        saved = pending.result(timeout=15)
    count = sum(
        compared(rule.name) == "strasse" for rule in TrendRule.objects.filter(retired_at=None)
    )
    assert count == 1, f"{isolation}: {count} active rules share the name after service {action}"
    assert not saved


def test_create_and_change_compete_for_a_name_released_by_retirement(lead, lead2):
    old, _ = write(lead, "Straße")
    editable, _ = write(lead2, "Night shift")
    with ThreadPoolExecutor(max_workers=2) as pool:
        with transaction.atomic():
            write(lead, "Unrelated procedure")
            retire(lead, old)
            add, one = background(pool, lambda: accepted(lambda: write(lead2, "STRASSE")))
            rename, two = background(
                pool, lambda: accepted(lambda: change(lead2, editable, name="Straße"))
            )
            wait_for_database_lock(one)
            wait_for_database_lock(two)
        results = [add.result(timeout=15), rename.result(timeout=15)]
    assert sorted(results) == [False, True]
    active = TrendRule.objects.filter(retired_at__isnull=True).values_list("name", flat=True)
    assert sum(compared(name) == "strasse" for name in active) == 1


def test_committed_outside_rule_is_seen_on_both_service_writes(lead):
    make_rule(lead, name="Ｓtraße check")
    editable, _ = write(lead, "Alternate check")
    assert not accepted(lambda: write(lead, "STRASSE CHECK"))
    assert not accepted(lambda: change(lead, editable, name="STRASSE CHECK"))


@pytest.mark.xfail(
    strict=True,
    reason=OUTSIDE_WRITER_LIMIT,
)
def test_service_cannot_finish_with_a_duplicate_if_a_concurrent_orm_import_commits_first(
    lead, lead2
):
    ready, finish = Event(), Event()

    def service_writer():
        with transaction.atomic():
            accepted(lambda: write(lead2, "STRASSE"))
            ready.set()
            assert finish.wait(15)

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with transaction.atomic():
                make_rule(lead, name="Straße")
                pending, pid = background(pool, service_writer)
                # A serialized writer may already be waiting on the import. Otherwise let
                # its service return, but commit its outer transaction only after the import.
                deadline = monotonic() + 12
                with connection.cursor() as cursor:
                    while not ready.wait(0.02):
                        cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                        if cursor.fetchone()[0]:
                            break
                        if pending.done():
                            pending.result()
                        assert monotonic() < deadline
        finally:
            finish.set()
        pending.result(timeout=15)
    rows = list(TrendRule.objects.filter(retired_at=None).values_list("name", flat=True))
    assert len({compared(name) for name in rows}) == len(rows), f"Committed active names: {rows}"
