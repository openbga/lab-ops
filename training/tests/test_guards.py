"""PostgreSQL checks for the integrity of the training register."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction

from accounts.acting import close_access
from core.models import AuditEvent
from documents.tests.test_concurrency import in_thread, outcome
from training import services
from training.models import Attendance, Review, TrainingRecord, TrainingRevision

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def test_history_and_rosters_cannot_be_rewritten_or_removed(lead, admin, basic):
    item = services.create_record(actor=lead, **basic)
    with pytest.raises(DatabaseError), transaction.atomic():
        Attendance.objects.create(revision=item, person=admin, name="Another attendee")
    services.review_record(
        actor=admin, record_id=item.record_id, expected_revision=1, note="Checked."
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        Attendance.objects.create(revision=item, person=admin, name="The reviewer")
    for table in (TrainingRevision, TrainingRecord, Attendance, Review):
        with pytest.raises(DatabaseError), transaction.atomic():
            table.objects.update(id=1234567)
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {connection.ops.quote_name(table._meta.db_table)}")
        assert table.objects.count() == 1


def test_no_incomplete_roster_gap_or_unattributed_revision(lead, basic):
    item = services.create_record(actor=lead, **basic)
    with pytest.raises(DatabaseError, match="Incomplete"), transaction.atomic():
        item.pk = None
        item.number = 2
        item.reason = "Corrected the register."
        item.save(force_insert=True)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS training_roster IMMEDIATE")
    for number, reason in [(3, "Missing intervening revision"), (2, "  ")]:
        with pytest.raises(DatabaseError), transaction.atomic():
            item.pk = None
            item.number = number
            item.reason = reason
            item.save(force_insert=True)


@pytest.mark.django_db(transaction=True)
def test_review_and_correction_of_one_revision_cannot_both_commit(lead, admin, basic):
    item = services.create_record(actor=lead, **basic)
    start = Barrier(2)
    fields = {"record_id": item.record_id, "expected_revision": item.revision}

    def review():
        start.wait(timeout=10)
        return services.review_record(actor=admin, note="Checked.", **fields)

    def correct():
        start.wait(timeout=10)
        return services.correct_record(
            actor=lead,
            reason="Attendance list corrected.",
            **fields,
            **{**basic, "attendees": [admin]},
        )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(work)) for work in (review, correct)]
        results = [outcome(future) for future in futures]
    assert sum(isinstance(result, ValidationError) for result in results) == 1, results
    assert sum(isinstance(result, TrainingRevision) for result in results) == 1, results
    assert AuditEvent.objects.filter(action__startswith="training.").count() == 2
    assert TrainingRevision.objects.count() + Review.objects.count() == 2
    assert not Attendance.objects.filter(person=admin, revision__review__reviewer=admin).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("who", ["manager", "attendee"])
def test_removing_a_role_before_the_write_takes_its_gates(who, lead, tech, basic, monkeypatch):
    account = lead if who == "manager" else tech
    started = Event()
    share = services.share_access

    def entering(ids):
        started.set()
        return share(ids)

    monkeypatch.setattr(services, "share_access", entering)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            close_access([account.pk])
            account.groups.clear()
            future = pool.submit(in_thread(lambda: services.create_record(actor=lead, **basic)))
            assert started.wait(timeout=10)
        refusal = outcome(future)
    assert isinstance(refusal, PermissionDenied if who == "manager" else ValidationError)
    assert not TrainingRecord.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="training.").exists()


@pytest.mark.django_db(transaction=True)
def test_migration_reverses_empty_but_preserves_existing_training(lead, basic):
    from django.db.migrations.executor import MigrationExecutor

    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("training", None)])
        assert TrainingRecord._meta.db_table not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(latest)
    item = services.create_record(actor=lead, **basic)
    try:
        with pytest.raises(DatabaseError, match="Cannot reverse training"):
            MigrationExecutor(connection).migrate([("training", None)])
    finally:
        # Empty later migrations may have reversed before reaching the populated table.
        MigrationExecutor(connection).migrate(latest)
    assert TrainingRevision.objects.get() == item
