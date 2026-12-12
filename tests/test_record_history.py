"""Exercise the shared revision contract on a small, synthetic aggregate."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.http import Http404

from core import history, signoffs
from core.audit import record_event
from core.models import AuditEvent, LabCertificate, RecordRevision, SignOff


@pytest.fixture
def owner(staff, monkeypatch):
    user = staff("history-owner", "admin")

    def authorize(actor, pk):
        if actor.pk != user.pk:
            raise PermissionDenied
        record = LabCertificate.objects.select_for_update().get(pk=pk)
        return history.Subject(record, record.authority, "/")

    adapter = history.Adapter(
        label="Certificate",
        authorize=authorize,
        fields=lambda record: {
            "Authority": record.authority,
            "Restricted": record.number,
            **({"Scope": record.program} if record.program else {}),
        },
        project=lambda actor, record, values: {
            k: v for k, v in values.items() if k != "Restricted"
        },
        events=lambda record: AuditEvent.objects.filter(
            object_type=record._meta.label_lower,
            object_id=str(record.pk),
            action__startswith="certificate.",
        ),
        signatures=lambda record: signoffs.for_record(record._meta.label_lower, record.pk),
        legacy_fields=lambda actor, record, event: (
            {},
            {"Authority": event.after.get("authority")},
        ),
    )
    monkeypatch.setattr(history, "_adapter", lambda family: adapter)
    return user


@transaction.atomic
@history.change
def _create(actor):
    record = LabCertificate.objects.create(authority="Example", number="hidden number")
    history.track("document", record, created=True)
    record_event(actor=actor, action="certificate.added", obj=record)
    return record


@transaction.atomic
@history.change
def _edit(actor, pk, *, reason="", proof=None, omit=False, **values):
    record = LabCertificate.objects.select_for_update().get(pk=pk)
    history.track("document", record)
    LabCertificate.objects.filter(pk=pk).update(**values)
    if not omit:
        record_event(actor=actor, action="certificate.edited", obj=record, reason=reason)
    if proof:
        signoffs.sign(
            signer=actor,
            meaning="reviewed",
            record_type=record._meta.label_lower,
            record_id=pk,
            facts=values,
        )
        record_event(actor=actor, action="certificate.reviewed", obj=record)


def test_replay_changes_and_compare_exact_states_after_projection(owner, staff):
    pk = _create(owner).pk
    _edit(owner, pk, program="Large", reason="New scope")
    _edit(owner, pk, program="", number="another hidden number", reason="Correct scope")
    report = history.read_history(owner, "document", pk)
    assert not report.incomplete
    assert "hidden number" not in repr(report)
    assert report.since == report.entries
    assert [e.number for e in report.revisions] == [1, 2, 3]
    assert report.entries[0].changes == (history.Change("Authority", None, "Example"),)
    assert report.entries[-1].changes == (history.Change("Scope", "Large", None),)
    assert report.entries[-1].reason == "Correct scope"
    assert report.entries[-1].actor == owner.username
    assert report.compare(3, 2) == (
        history.Change("Authority", "Example", "Example"),
        history.Change("Scope", None, "Large"),
    )
    assert report.compare(1, 3) == (history.Change("Authority", "Example", "Example"),)
    with pytest.raises(Http404):
        report.compare(1, 4)
    with pytest.raises(PermissionDenied):
        history.read_history(staff("someone", "admin"), "document", pk)


def test_missing_event_even_on_bulk_update_and_missing_reason_roll_back(owner):
    pk = _create(owner).pk
    with pytest.raises(RuntimeError, match="No change event"):
        _edit(owner, pk, authority="Other", reason="Changed name", omit=True)
    for reason in ("", "  "):
        with pytest.raises(ValidationError):
            _edit(owner, pk, authority="Other", reason=reason)
    assert LabCertificate.objects.get(pk=pk).authority == "Example"
    assert AuditEvent.objects.filter(action__startswith="certificate.").count() == 1
    assert RecordRevision.objects.filter(family="document", record_id=pk).count() == 1


def test_signing_excludes_own_transition_and_exports_do_not_advance_it(owner):
    record = _create(owner)
    pk = record.pk
    shown = history.read_history(owner, "document", pk)
    proof = SimpleNamespace(kind="document_review", history_boundary=shown.boundary)
    _edit(owner, pk, authority="Updated", reason="Reviewed", proof=proof)
    signed = history.read_history(owner, "document", pk)
    assert signed.since == ()
    assert signed.signed_boundary.intact
    assert signed.entries[-1].signatures == signed.signatures == (signed.signed_boundary,)
    assert len(signed.entries[-1].event_ids) == 2
    record_event(actor=owner, action="history.exported", obj=record)
    assert signed == history.read_history(owner, "document", pk)
    _edit(owner, pk, program="Expanded", reason="Additional scope")
    after = history.read_history(owner, "document", pk)
    assert after.since == (after.entries[-1],)
    assert history.read_history(owner, "document", pk, kinds={"other"}).since == after.entries
    for token in (
        "",
        shown.boundary,
        signed.boundary,
        history.read_history(owner, "other", pk).boundary,
    ):
        with pytest.raises(ValidationError, match="history changed"):
            _edit(
                owner,
                pk,
                program="Stale",
                reason="Reviewed",
                proof=SimpleNamespace(kind="document_review", history_boundary=token),
            )
    assert SignOff.objects.filter(record_type=record._meta.label_lower, record_id=pk).count() == 1
    assert history.read_history(owner, "document", pk) == after


def test_older_records_keep_partial_events_and_locked_baseline(owner):
    record = LabCertificate.objects.create(authority="Earlier", number="hidden number")
    event = record_event(
        actor=owner,
        action="certificate.added",
        obj=record,
        after={"authority": "Earlier", "number": record.number},
        reason="hidden reason",
    )
    old = history.read_history(owner, "document", record.pk)
    assert old.current == (history.Change("Authority", None, "Earlier"),)
    assert old.incomplete and old.entries[0].partial and not old.revisions
    assert old.entries[0].event_ids == (str(event.pk),)
    _edit(owner, record.pk, program="Expanded", reason="New scope")
    _edit(owner, record.pk, authority="New name", reason="Correct name")
    report = history.read_history(owner, "document", record.pk)
    assert report.incomplete and report.entries[0] == old.entries[0]
    assert "hidden" not in repr(report)
    assert report.compare(1, 2) == (
        history.Change("Authority", "Earlier", "New name"),
        history.Change("Scope", "Expanded", "Expanded"),
    )


def test_revision_guards_refuse_mutation_or_unreasoned_edit(owner):
    pk = _create(owner).pk
    rows = RecordRevision.objects.filter(family="document", record_id=pk)
    for attempt in (lambda: rows.update(reason="Replacement"), rows.delete):
        with (
            pytest.raises(DatabaseError, match="cannot be updated or deleted"),
            transaction.atomic(),
        ):
            attempt()
    original = rows.get()
    original.pk = None
    original.number = 2
    original.reason = "  "
    with pytest.raises(IntegrityError, match="record_revision_reason"), transaction.atomic():
        original.save(force_insert=True)


def test_nested_changes_commit_one_ordered_revision_and_keep_actor(owner):
    pk = _create(owner).pk

    @transaction.atomic
    @history.change(automatic_reason="Apply the scheduled scope change")
    def expand():
        _edit(owner, pk, program="Initial")
        _edit(owner, pk, program="Revised")

    expand()
    original = owner.username
    owner.username = "changed"
    owner.save(update_fields=["username"])
    report = history.read_history(owner, "document", pk)
    assert len(report.revisions) == 2
    entry = report.revisions[-1]
    assert entry.actor == original and len(entry.event_ids) == 2
    assert entry.reason == "Apply the scheduled scope change"
    assert entry.changes == (history.Change("Scope", None, "Revised"),)


def test_history_does_not_discover_unknown_models(db):
    with pytest.raises(Http404):
        history.read_history(None, "accounts.user", 1)


def test_hidden_events_redact_reason_and_invalidate_shown_history(owner, monkeypatch):
    from dataclasses import replace

    pk = _create(owner).pk
    _edit(owner, pk, number="Restricted", reason="Private note")
    can_read = True
    adapter = replace(
        history._adapter("document"),
        visible_event=lambda actor, record, event: can_read or event.action != "certificate.edited",
    )
    monkeypatch.setattr(history, "_adapter", lambda family: adapter)
    shown = history.read_history(owner, "document", pk)
    assert shown.entries[-1].reason == "Private note"
    can_read = False
    limited = history.read_history(owner, "document", pk)
    assert len(limited.entries) == 1
    assert "Private note" not in repr(limited)
    with pytest.raises(ValidationError, match="history changed"):
        _edit(
            actor=owner,
            pk=pk,
            authority="Renamed",
            reason="Reviewed",
            proof=SimpleNamespace(kind="document_review", history_boundary=shown.boundary),
        )


def test_saved_reason_is_frozen_on_revision_and_event(owner):
    from core.models import ChangeReason

    pk = _create(owner).pk
    choice = ChangeReason.objects.create(text="Planned extension")

    @transaction.atomic
    @history.change(propagate_reason=True)
    def update(*, reason):
        record = LabCertificate.objects.select_for_update().get(pk=pk)
        history.track("document", record)
        record.program = "Expanded"
        record.save(update_fields=["program"])
        return record_event(actor=owner, action="certificate.extended", obj=record)

    event = update(reason=choice)
    ChangeReason.objects.filter(pk=choice.pk).update(active=False)
    assert event.reason == "Planned extension"
    assert history.read_history(owner, "document", pk).entries[-1].reason == event.reason
    with pytest.raises(ValidationError, match="active reason"):
        update(reason=choice)


@pytest.mark.django_db(transaction=True)
def test_concurrent_signers_recheck_the_displayed_boundary_under_the_lock(owner):
    pk = _create(owner).pk
    shown = history.read_history(owner, "document", pk)
    barrier = Barrier(2)

    def attempt(name):
        try:
            barrier.wait(timeout=15)
            _edit(
                actor=owner,
                pk=pk,
                authority=name,
                reason="Review",
                proof=SimpleNamespace(kind="document_review", history_boundary=shown.boundary),
            )
            return "signed"
        except ValidationError as error:
            assert "history changed" in str(error)
            return "stale"
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, ["First", "Second"])) == ["signed", "stale"]
    signed = history.read_history(owner, "document", pk)
    assert len(signed.signatures) == 1
    assert len(signed.revisions) == 2
    assert not signed.since


def test_sparse_event_after_indexed_signature_is_included_in_next_review(owner):
    record = _create(owner)
    shown = history.read_history(owner, "document", record.pk)
    _edit(
        actor=owner,
        pk=record.pk,
        authority="New",
        reason="Reviewed",
        proof=SimpleNamespace(kind="document_review", history_boundary=shown.boundary),
    )
    event = record_event(
        actor=owner,
        action="certificate.older_writer",
        obj=record,
        after={"authority": "Later"},
    )
    report = history.read_history(owner, "document", record.pk)
    assert report.incomplete
    assert len(report.since) == 1
    assert report.since[0].event_ids == (str(event.pk),)
    assert report.since[0].partial
