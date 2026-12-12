"""Migration reversal while ordinary audit writes and record pages are in progress."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from internal_audits import selectors, services
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.test_examined import add, capa, nc, record_args  # noqa: F401
from internal_audits.tests.test_examined_files import add as add_file
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_review_examined_round1_database import downgrade
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "action", ["ticket", "nc", "capa", "document", "record", "file", "withdraw", "report", "ack"]
)
def test_a_write_holding_the_audit_can_finish_before_reversal(
    running, sup, manager, make_ticket, make_document, lis, request, action
):
    actor = manager if action == "ack" else sup
    if action == "ticket":
        write = partial(add, actor, running, "ticket", make_ticket().number)
    elif action in ("nc", "capa"):
        write = partial(add, actor, running, "quality", request.getfixturevalue(action).number)
    elif action == "document":
        write = partial(add, actor, running, "document", make_document().number)
    elif action == "record":
        write = partial(
            go,
            services.link_examined_record,
            actor,
            running,
            reason="Cite the external evidence.",
            **record_args(lis),
        )
    elif action == "file":
        write = partial(add_file, actor, running)
    else:
        (item,) = add_file(sup, running)
        if action == "withdraw":
            write = partial(
                go, services.withdraw_file, actor, running, audit_file=item, reason="Retired."
            )
        elif action == "report":
            write = partial(prepare_and_sign, actor, running, summary="Synthetic inspection.")
        else:
            prepare_and_sign(sup, running, summary="Synthetic inspection.")
            write = partial(go, services.acknowledge, actor, running, reason="Reviewed the report.")

    before = fresh(running)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '4s'")
                services._lock(actor, running, before.revision)
                pid, reversal = submit(pool, downgrade)
                assert wait_until_finished_or_blocked(pid, reversal) == "blocked"
                write()
            error = reversal.exception(timeout=20)
        assert isinstance(error, DatabaseError) and "cannot be reversed" in str(error)
        assert type(running).objects.only("revision").get(pk=running.pk).revision > before.revision
        if action == "withdraw":
            assert fresh(item).withdrawal_reason == "Retired."
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_an_audit_detail_read_finishes_its_evidence_panels_before_reversal(
    running, sup, client, monkeypatch
):
    (item,) = add_file(sup, running)
    client.force_login(sup)
    read_rows = selectors.examined_rows
    pending = []
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with ThreadPoolExecutor(1) as pool:

            def during_read(*args, **kwargs):
                pid, reversal = submit(pool, downgrade)
                pending.append(reversal)
                assert wait_until_finished_or_blocked(pid, reversal) == "blocked"
                return read_rows(*args, **kwargs)

            monkeypatch.setattr(selectors, "examined_rows", during_read)
            response = client.get(url("detail", running.pk))
            assert response.status_code == 200 and item.description in response.text
            (reversal,) = pending
            assert "cannot be reversed" in str(reversal.exception(timeout=20))
    finally:
        MigrationExecutor(connection).migrate(latest)


# Adopted (round 3) as a documented limit (docs/architecture.md, internal audits migration 0002):
# reversing it is a maintenance step run with the application stopped; beside live traffic a page
# that reads links and then audits can meet it in the other order (PostgreSQL ends one of the two;
# nothing is lost).
@pytest.mark.xfail(
    strict=True, reason="Documented limit: reverse 0002 with the application stopped"
)
def test_reversal_leaves_the_audit_available_to_a_quality_page_already_reading_links(
    modules_on, request, sup, client, monkeypatch
):
    parent = request.getfixturevalue("nc")
    client.force_login(sup)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    read_findings = selectors.answering_links
    lock_pairs = []

    def bounded_reversal():
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '3s'")
        downgrade()

    try:
        with ThreadPoolExecutor(1) as pool:

            def before_finding_read(*args, **kwargs):
                # The actual GET has read its linked records in its normal one_reading.
                # Observe which tables the reversal holds and needs before letting the
                # page continue. The bounded DDL wait keeps both transactions independent.
                pid, reversal = submit(pool, bounded_reversal)
                if wait_until_finished_or_blocked(pid, reversal) == "blocked":
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            SELECT held.relname, waiting.relname, w.mode
                            FROM pg_locks h
                            JOIN pg_class held ON held.oid = h.relation
                            JOIN pg_locks w ON w.pid = h.pid AND NOT w.granted
                            JOIN pg_class waiting ON waiting.oid = w.relation
                            WHERE h.pid = %s AND h.granted AND h.mode = 'AccessExclusiveLock'
                              AND held.relname = 'internal_audits_audit'
                            """,
                            [pid],
                        )
                        lock_pairs.extend(cursor.fetchall())
                error = reversal.exception(timeout=15)
                assert error is None or "lock timeout" in str(error)
                return read_findings(*args, **kwargs)

            monkeypatch.setattr(selectors, "answering_links", before_finding_read)
            response = client.get(reverse("nonconformance:detail", args=[parent.pk]))
            assert response.status_code == 200 and parent.number in response.text
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert lock_pairs == [], (
        f"Reversal held the page's next table while waiting on it: {lock_pairs}"
    )
