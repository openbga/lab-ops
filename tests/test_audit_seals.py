"""Audit seals over synthetic history, including changes made outside the application."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from accounts.models import SignInEvent
from core import audit_seals, signoffs
from core.models import AccessRecord, AuditEvent, AuditSeal, AuditSealMember, SignOff

pytestmark = pytest.mark.django_db


def _access():
    return AccessRecord.objects.create(
        account_id=5, capacity="laboratory", kind="ticket", ticket_id=19
    )


@pytest.fixture
def histories(staff):
    person = staff("synthetic_signer", "supervisor")
    return [
        AuditEvent.objects.create(
            actor=person,
            action="synthetic.change",
            object_type="example",
            object_id="11",
            before={"detail": "Synthetic value"},
            after={"list": [1, "two", {"three": None}]},
        ),
        _access(),
        SignInEvent.objects.create(
            user=person, kind="signed_in", session=uuid4(), address="2001:db8::1"
        ),
        signoffs.sign(
            signer=person,
            record_type="example",
            record_id=11,
            meaning=SignOff.Meaning.REVIEWED,
            facts={"note": "Synthetic value"},
        ),
    ]


def test_all_stored_columns_are_covered():
    for model, fields in audit_seals._FIELDS.values():
        assert set(fields.split()) == {f.attname for f in model._meta.concrete_fields}


def test_empty_chain_and_mixed_batches(histories, monkeypatch, django_assert_max_num_queries):
    monkeypatch.setattr(audit_seals, "BATCH_SIZE", 3)
    initial = audit_seals.verify()
    assert initial.ok and initial.latest is None and initial.pending == 4
    with pytest.raises(ValueError):
        initial.checkpoint()

    written = audit_seals.seal()
    assert written.ok and written.added == written.records == 4 and written.seals == 2
    assert written.latest.previous_hash == AuditSeal.objects.get(pk=1).seal_hash
    checkpoint = written.checkpoint()
    assert "Synthetic" not in checkpoint and len(checkpoint) <= audit_seals.CHECKPOINT_LIMIT
    assert audit_seals.seal().added == 0
    _access()
    with django_assert_max_num_queries(10):
        read = audit_seals.verify(checkpoint=checkpoint)
    assert read.ok and read.pending == 1 and read.records == 4 and read.seals == 2
    extended = audit_seals.seal(checkpoint=checkpoint)
    assert extended.ok and extended.added == 1 and extended.seals == 3
    assert audit_seals.verify(checkpoint=checkpoint).ok


def test_empty_job_and_checkpoint_key_rotation(settings):
    assert audit_seals.seal().latest is None
    _access()
    signed = audit_seals.seal().checkpoint()
    old_key = settings.SECRET_KEY
    settings.SECRET_KEY = "synthetic-replacement"
    settings.SECRET_KEY_FALLBACKS = []
    assert not audit_seals.verify(checkpoint=signed).ok
    settings.SECRET_KEY_FALLBACKS = [old_key]
    assert audit_seals.verify(checkpoint=signed).ok
    _access()
    for bad in (signed + "x", "x" * 1025, "☃", "", object()):
        assert not audit_seals.seal(checkpoint=bad).ok
    assert AuditSeal.objects.count() == 1


@pytest.mark.parametrize("model", [AuditSeal, AuditSealMember])
def test_postgres_protects_stored_seals(model):
    _access()
    assert audit_seals.seal().ok
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        model.objects.update(**{model._meta.pk.name: 2})
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {model._meta.db_table}")


def test_invalid_sign_off_checksum_aborts_entire_run(monkeypatch):
    monkeypatch.setattr(audit_seals, "BATCH_SIZE", 1)
    _access()
    SignOff.objects.create(
        record_type="example",
        record_id=2,
        meaning="approved",
        signed_by_id=1,
        signed_at=timezone.now(),
        content="Synthetic value",
        checksum="0" * 64,
    )
    result = audit_seals.seal()
    assert not result.ok and "checksum" in result.problem
    assert not AuditSeal.objects.exists() and not AuditSealMember.objects.exists()
    assert "Synthetic" not in result.problem


@contextmanager
def _alter_history(model, trigger):
    # Emulate an owner changing history on this disposable test database only.
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(f"ALTER TABLE {model._meta.db_table} DISABLE TRIGGER {trigger}")
        try:
            yield
        finally:
            cursor.execute(f"ALTER TABLE {model._meta.db_table} ENABLE TRIGGER {trigger}")


@pytest.mark.parametrize(
    ("index", "trigger", "changes"),
    [
        (0, "audit_immutable", {"after": {"patient": "Synthetic value"}}),
        (1, "access_record_immutable", {"ticket_id": 42}),
        (2, "accounts_sign_in_event_immutable", {"user_agent": "Synthetic value"}),
        (3, "sign_off_immutable", {"request_ref": "Synthetic value"}),
        (1, "access_record_immutable", None),
    ],
)
def test_tampered_history_blocks_extension(histories, index, trigger, changes):
    assert audit_seals.seal().ok
    model = type(histories[index])
    with _alter_history(model, trigger):
        if changes:
            model.objects.update(**changes)
        else:
            model.objects.all().delete()
    _access()
    for result in (audit_seals.verify(), audit_seals.seal()):
        assert not result.ok and "Synthetic" not in result.problem
        with pytest.raises(ValueError):
            result.checkpoint()
    assert AuditSeal.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_late_lower_id_and_concurrent_first_seal():
    def run(barrier):
        try:
            barrier.wait(timeout=10)
            return audit_seals.seal()
        finally:
            connection.close()

    with transaction.atomic(), ThreadPoolExecutor(max_workers=2) as workers:
        early = _access()

        def commit_later_key():
            try:
                return _access().pk
            finally:
                connection.close()

        assert workers.submit(commit_later_key).result(timeout=10) > early.pk
        barrier = Barrier(2)
        jobs = [workers.submit(run, barrier) for _ in range(2)]
        results = [job.result(timeout=10) for job in jobs]
        assert all(r.ok and r.seals == 1 and r.records == 1 for r in results)
        assert sorted(r.added for r in results) == [0, 1]
    assert audit_seals.seal().added == 1
    assert audit_seals.verify().records == 2


@pytest.mark.parametrize(
    "altered",
    [
        {"seal_hash": "1" * 64},
        {"records_hash": "2" * 64},
        {"previous_hash": "3" * 64},
        {"sealed_at": timezone.now()},
        {"record_count": 11},
    ],
)
def test_altered_seal_cannot_be_extended(altered):
    _access()
    assert audit_seals.seal().ok
    with _alter_history(AuditSeal, "audit_seal_immutable"):
        AuditSeal.objects.update(**altered)
    _access()
    assert not audit_seals.verify().ok
    assert not audit_seals.seal().ok
    assert AuditSeal.objects.count() == 1


def _remove_batch(number):
    with _alter_history(AuditSealMember, "audit_member_immutable"):
        AuditSealMember.objects.filter(seal_id=number).delete()
    with _alter_history(AuditSeal, "audit_seal_immutable"):
        AuditSeal.objects.filter(pk=number).delete()


def test_missing_interior_batch_leaves_a_gap():
    for _ in range(3):
        _access()
        assert audit_seals.seal().ok
    _remove_batch(2)
    assert "gap" in audit_seals.verify().problem
    assert not audit_seals.seal().ok


def test_external_copy_detects_a_missing_or_replaced_tail():
    _access()
    first = audit_seals.seal().checkpoint()
    _access()
    second = audit_seals.seal().checkpoint()
    _remove_batch(2)
    assert audit_seals.verify(checkpoint=first).ok
    assert not audit_seals.verify(checkpoint=second).ok
    assert not audit_seals.seal(checkpoint=second).ok
    # Another row ensures the replacement has a different digest, even on a frozen clock.
    _access()
    assert audit_seals.seal().ok
    assert audit_seals.verify(checkpoint=first).ok
    assert not audit_seals.verify(checkpoint=second).ok


def test_distinct_json_numbers_are_distinct_even_when_floats_would_be_equal(histories):
    def set_number(value):
        with _alter_history(AuditEvent, "audit_immutable"), connection.cursor() as cursor:
            cursor.execute("UPDATE core_auditevent SET after = %s::jsonb", [value])

    set_number("0.1000000000000000001")
    assert audit_seals.seal().ok
    assert audit_seals.verify().ok
    set_number("0.1000000000000000002")
    assert not audit_seals.verify().ok


@pytest.mark.django_db(transaction=True)
def test_verification_uses_one_database_snapshot():
    _access()
    assert audit_seals.seal().ok

    def append():
        try:
            _access()
            assert audit_seals.seal().ok
        finally:
            connection.close()

    def interleave(execute, sql, params, many, context):
        if 'FROM "core_auditsealmember"' in sql:
            with ThreadPoolExecutor(max_workers=1) as worker:
                worker.submit(append).result(timeout=10)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(interleave):
        snapshot = audit_seals.verify()
    assert snapshot.ok and snapshot.records == 1 and snapshot.pending == 0
    assert audit_seals.verify().records == 2


@pytest.mark.django_db(transaction=True)
def test_reverse_migration_refuses_to_remove_seals():
    _access()
    anchor = audit_seals.seal().checkpoint()
    executor = MigrationExecutor(connection)
    # Target only the audit seal migration, independent of other apps' rollbacks.
    migration = next(
        item
        for (app, name), item in executor.loader.disk_migrations.items()
        if app == "core" and name.endswith("_audit_seals")
    )
    before = executor.loader.project_state((migration.app_label, migration.name), at_end=False)
    with pytest.raises(DatabaseError, match="Cannot remove recorded audit seals"):
        executor.unapply_migration(before, migration)
    assert audit_seals.verify(checkpoint=anchor).ok
