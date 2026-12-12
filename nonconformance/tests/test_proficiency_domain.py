"""Eligibility, aggregate revisions and transactional links for supplied event results."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404
from django.utils import timezone

from accounts.models import User
from core.models import AuditEvent, RecordRevision, SignOff
from jobs.actor import system_account
from locations.models import PerformingLaboratory
from nonconformance import proficiency, proficiency_signing, services
from nonconformance.models import Nonconformance, ProficiencyEvent, Severity, Source
from nonconformance.tests.test_review_trends_round3_writers import (
    background,
    wait_for_database_lock,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]
REASON = "The program supplied a correction."


@pytest.fixture
def details(tech, lead2):
    return dict(
        program="Example program review",
        reference="SPR-01",
        due_on=timezone.localdate() - timedelta(days=2),
        analyst=tech,
        director=lead2,
        laboratory=PerformingLaboratory.objects.create(name="Example Laboratory", code="EX"),
    )


@pytest.fixture
def event(lead, details):
    return proficiency.create_event(actor=lead, **details)


def _sign(event, actor, sign):
    return sign(
        actor=actor,
        event=event,
        expected_revision=event.revision,
        shown_digest=proficiency_signing.preview(event, actor)["digest"],
        proof=None,
    )


@pytest.fixture
def signed(event, tech, lead2):
    event = _sign(event, tech, proficiency_signing.sign_analyst)
    return _sign(event, lead2, proficiency_signing.sign_director)


def evaluate(actor, event, **changes):
    values = dict(
        score="A / 17.00 points",
        acceptable=False,
        evaluation="Program decision recorded.",
        severity=Severity.MAJOR,
        expected_revision=event.revision,
    )
    return proficiency.evaluate(actor=actor, event=event, **{**values, **changes})


def test_register_and_read_only_for_active_staff(
    admin, lead, tech, portal, agent, no_role, event, details, module_on
):
    machine = system_account()
    User.objects.filter(pk=machine.pk).update(is_active=True)
    machine.groups.add(*lead.groups.all())
    portal.groups.add(*lead.groups.all())
    User.objects.filter(pk=lead.pk).update(is_active=False)
    for user in (machine, portal, no_role, lead):
        assert not proficiency.analysts().filter(pk=user.pk).exists()
        assert not proficiency.can_manage(user)
        with pytest.raises(PermissionDenied):
            proficiency.staff_events(user)
        with pytest.raises(PermissionDenied):
            proficiency.create_event(actor=user, **details)
        with pytest.raises(ValidationError, match="analyst"):
            proficiency.create_event(actor=admin, **{**details, "analyst": user})
    assert proficiency.can_manage(admin)
    assert list(proficiency.staff_events(agent)) == [event]
    assert str(event) == f"PT-{event.pk:06d}"
    assert event.status == "Awaiting analyst"
    assert not proficiency.can_manage(tech)
    with pytest.raises(PermissionDenied):
        proficiency.create_event(actor=tech, **details)
    with pytest.raises(PermissionDenied):
        proficiency.update_event(
            actor=tech, event=event, expected_revision=1, reason=REASON, **details
        )
    with pytest.raises(PermissionDenied):
        evaluate(tech, event)
    module_on.is_enabled = False
    module_on.save()
    with pytest.raises(Http404):
        proficiency.staff_events(admin)
    with pytest.raises(Http404):
        proficiency.create_event(actor=admin, **details)
    with pytest.raises(Http404):
        evaluate(admin, event)


def test_require_distinct_current_assignments_and_valid_details(details, admin, lead2, tech):
    for change in (
        {"analyst": lead2},
        {"director": tech},
        {"director": None},
        {"analyst": None},
        {"due_on": timezone.now()},
        {"program": " "},
        {"reference": "x" * 101},
    ):
        with pytest.raises(ValidationError):
            proficiency.create_event(actor=admin, **{**details, **change})
    lead2.groups.clear()
    with pytest.raises(ValidationError, match="director"):
        proficiency.create_event(actor=admin, **details)
    assert not ProficiencyEvent.objects.exists()


def test_only_corrected_details_clear_signatures(signed, details, lead, agent):
    def correct(**changes):
        return proficiency.update_event(
            actor=lead,
            event=signed,
            expected_revision=signed.revision,
            **{"reason": REASON, **details, **changes},
        )

    with pytest.raises(ValidationError, match="reason"):
        correct(reason="  ", analyst=agent)
    with pytest.raises(ValidationError, match="Change at least"):
        correct(reference=f" {signed.reference} ")
    signed.refresh_from_db()
    assert signed.status == "Awaiting evaluation"
    changed = correct(analyst=agent)
    assert changed.status == "Awaiting analyst"
    assert changed.analyst == agent
    assert changed.director_sign_off_id is changed.analyst_sign_off_id is None
    assert SignOff.objects.count() == 2
    with pytest.raises(ValidationError, match="changed"):
        correct(analyst=lead)
    with pytest.raises(ValidationError, match="both sign"):
        evaluate(lead, changed)


def test_supplied_evaluation_opens_one_independent_nonconformance(signed, admin, lead, tech):
    initial = evaluate(lead, signed, acceptable=True)
    assert initial.status == "Acceptable" and initial.nonconformance is None
    assert initial.score == "A / 17.00 points"
    assert initial.evaluated_by == lead and initial.evaluated_at
    with pytest.raises(ValidationError, match="reason"):
        evaluate(lead, initial)
    with pytest.raises(ValidationError, match="Change at least"):
        evaluate(lead, initial, acceptable=True, reason=REASON)
    failed = evaluate(admin, initial, reason=REASON)
    nc = Nonconformance.objects.get()
    assert failed.status == "Unacceptable" and failed.nonconformance == nc
    assert nc.source == Source.PROFICIENCY and nc.severity == Severity.MAJOR
    assert nc.raised_by == admin and nc.laboratory == signed.laboratory
    assert signed.number in nc.title and signed.number in nc.description
    assert initial.score not in nc.description
    services.set_owner(actor=lead, nc=nc, owner=tech, expected_revision=nc.revision, reason=REASON)
    revised = evaluate(lead, failed, acceptable=True, reason=REASON)
    assert revised.nonconformance == nc
    final = evaluate(lead, revised, severity="", reason=REASON)
    assert final.nonconformance == nc
    nc.refresh_from_db()
    assert nc.owner == tech and nc.revision == 2 and Nonconformance.objects.count() == 1
    assert AuditEvent.objects.filter(action="nonconformance.raised").count() == 1
    assert RecordRevision.objects.filter(family="nc", record_id=nc.pk).count() == 2
    assert RecordRevision.objects.filter(family="proficiency").count() == final.revision


def test_score_format_outcome_and_severity_are_explicit(signed, lead, details):
    for change in (
        {"acceptable": 0},
        {"acceptable": None},
        {"score": 7},
        {"score": " "},
        {"score": "0" * 81},
        {"evaluation": "\n"},
        {"severity": ""},
        {"severity": "other"},
    ):
        with pytest.raises(ValidationError):
            evaluate(lead, signed, **change)
    assert not Nonconformance.objects.exists()
    supplied = "  00.00   pts  "
    done = evaluate(lead, signed, score=supplied, acceptable=True, severity="")
    done.refresh_from_db()
    assert done.score == supplied
    with pytest.raises(ValidationError, match="Only the evaluation"):
        proficiency.update_event(
            actor=lead,
            event=done,
            expected_revision=done.revision,
            reason=REASON,
            **{**details, "reference": "SPR-02"},
        )


def test_retired_laboratory_stays_on_event_only(signed, lead, details):
    lab = details["laboratory"]
    PerformingLaboratory.objects.filter(pk=lab.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="active performing laboratory"):
        proficiency.create_event(actor=lead, **details)
    result = evaluate(lead, signed)
    assert result.laboratory_id == lab.pk and result.nonconformance.laboratory is None


def test_status_filters_match_at_every_stage(event, lead, lead2, tech):
    rows = proficiency.staff_events(tech)

    def check(current):
        assert [
            label
            for key, label in proficiency.STATES.items()
            if proficiency.filter_state(rows, key).exists()
        ] == [current.status]

    check(event)
    event = _sign(event, tech, proficiency_signing.sign_analyst)
    check(event)
    event = _sign(event, lead2, proficiency_signing.sign_director)
    check(event)
    event = evaluate(lead, event, acceptable=True)
    check(event)
    check(evaluate(lead, event, reason=REASON))


@pytest.mark.parametrize("omitted", [services, proficiency])
def test_missing_audit_rolls_back_both_records_and_revisions(signed, lead, monkeypatch, omitted):
    before = AuditEvent.objects.count(), RecordRevision.objects.count()
    monkeypatch.setattr(omitted, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="No change event"):
        evaluate(lead, signed)
    signed.refresh_from_db()
    assert signed.status == "Awaiting evaluation" and signed.revision == 3
    assert not Nonconformance.objects.exists()
    assert (AuditEvent.objects.count(), RecordRevision.objects.count()) == before


def test_database_preserves_identity_sequence_and_original_link(signed, lead, details):
    rows = ProficiencyEvent.objects.filter(pk=signed.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        rows.delete()
    for change in (
        {"created_by": signed.analyst},
        {"director_sign_off": None},
        {"program": "Changed"},
        {"score": "A"},
        {"acceptable": True},
        {"revision": signed.revision + 2},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            rows.update(**{"revision": signed.revision + 1, **change})
    other = proficiency.create_event(actor=lead, **details)
    with pytest.raises(DatabaseError, match="analyst signature"), transaction.atomic():
        ProficiencyEvent.objects.filter(pk=other.pk).update(
            analyst_sign_off=signed.analyst_sign_off, revision=2
        )
    failed = evaluate(lead, signed)
    accepted = evaluate(lead, failed, acceptable=True, reason=REASON)
    with pytest.raises(DatabaseError, match="first proficiency"), transaction.atomic():
        rows.update(nonconformance=None, revision=accepted.revision + 1)
    with pytest.raises(DatabaseError, match="unevaluated"), transaction.atomic():
        rows.update(reference="SPR-02", revision=accepted.revision + 1)


def test_reverse_migration_refuses_to_drop_events(event):
    with pytest.raises(IrreversibleError, match="Proficiency testing"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("nonconformance", "0016_notice_evidence")])
    event.refresh_from_db()
    assert event.reference == "SPR-01"


@pytest.mark.django_db(transaction=True)
def test_concurrent_unacceptable_evaluations_open_only_one_record(signed, lead, admin):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first = evaluate(lead, signed)
            waiting, pid = background(pool, lambda: evaluate(admin, signed))
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="changed"):
            waiting.result(timeout=15)
    assert Nonconformance.objects.get() == first.nonconformance
    assert AuditEvent.objects.filter(action="proficiency.evaluated").count() == 1


@pytest.mark.django_db(transaction=True)
def test_pending_role_removal_refuses_assignment(lead, details):
    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        details["director"].groups.clear()
        attempt, _ = background(pool, lambda: proficiency.create_event(actor=lead, **details))
        with pytest.raises(ValidationError, match="editing an assigned account"):
            attempt.result(timeout=15)
    assert not ProficiencyEvent.objects.exists()
