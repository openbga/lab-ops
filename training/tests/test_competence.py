"""Administrative assessments and permissions reported by a laboratory."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier, Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404

from accounts.acting import close_access
from accounts.models import User
from core.models import AuditEvent
from documents.services import laboratory_today
from documents.tests.test_concurrency import in_thread, outcome
from training.competence import selectors, services
from training.competence.models import (
    MAX_ELEMENTS,
    Assessment,
    AssessmentElement,
    AssessmentRecord,
    Authorization,
    AuthorizationRecord,
    Outcome,
    Withdrawal,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

AREA = "Dispatch desk handoff"
DAY = date(2024, 1, 31)
ELEMENT = {"name": "Shift log", "assessed_on": DAY, "method": "Discussion"}
FACTS = {
    "assessed_on": DAY,
    "assessor": "Brook Example",
    "assessor_role": "Desk coordinator",
    "outcome": Outcome.FURTHER_WORK,
    "repeat_months": 1,
    "elements": [
        {"name": "Contact list", "assessed_on": date(2024, 1, 30), "method": "Review"},
        ELEMENT,
    ],
}
GRANT = {"granted_on": DAY, "authorizer": "Robin Example"}
WITHDRAW = {
    "withdrawn_on": date(2024, 2, 1),
    "withdrawn_by": "Jordan Example",
    "reason": "Changed assignment",
}


def edit(entry):
    return {"record_id": entry.record_id, "expected_revision": entry.revision}


def assess(actor, person, **changes):
    return services.record_assessment(
        actor=actor, person=person, **{"area": AREA, **FACTS, **changes}
    )


def grant(actor, person, **changes):
    return services.grant_authorization(
        actor=actor, person=person, **{"task": AREA, **GRANT, **changes}
    )


def events_for(entry):
    return list(
        AuditEvent.objects.filter(
            object_type=entry.record._meta.label_lower, object_id=str(entry.record_id)
        )
    )


def test_corrections_repeats_and_voids_preserve_the_previous_facts_and_due_dates(tech, lead, admin):
    first = assess(lead, tech, area=f" {AREA} ")
    assert first.record.area == AREA and first.next_on == date(2024, 2, 29)
    assert not selectors.authorizations(lead).exists()
    with pytest.raises(ValidationError, match="already"):
        assess(lead, tech, area=AREA.upper())
    with pytest.raises(ValidationError, match="required"):
        services.correct_assessment(actor=lead, reason=" ", **edit(first), **FACTS)
    with pytest.raises(ValidationError, match="Change at least"):
        services.correct_assessment(actor=lead, reason="Error", **edit(first), **FACTS)
    corrected = services.correct_assessment(
        actor=admin,
        **edit(first),
        reason="Copied wrong method",
        **{**FACTS, "elements": [FACTS["elements"][0], {**ELEMENT, "method": "Interview"}]},
    )
    with pytest.raises(ValidationError, match="changed"):
        services.reassess(actor=lead, **edit(first), **FACTS)
    with pytest.raises(ValidationError, match="previous"):
        services.reassess(
            actor=lead,
            **edit(corrected),
            **{**FACTS, "assessed_on": date(2024, 1, 30), "elements": FACTS["elements"][:1]},
        )
    latest = services.reassess(
        actor=lead,
        **edit(corrected),
        **{**FACTS, "assessed_on": date(2024, 2, 2), "outcome": Outcome.PASS, "repeat_months": 3},
    )
    assert selectors.assessments(tech).get() == latest
    assert latest.next_on == date(2024, 5, 2)
    assert not selectors.authorizations(tech).exists()
    void = services.void_assessment(actor=admin, **edit(latest), reason="Wrong area")
    assert selectors.assessments(lead).get() == void
    assert void.voided and void.next_on is None
    with pytest.raises(ValidationError, match="voided"):
        services.correct_assessment(actor=admin, **edit(void), reason="Update", **FACTS)
    new = services.reassess(actor=lead, **edit(void), **FACTS)
    entries = list(selectors.assessment_history(tech, first.record_id))
    assert entries == [new, void, latest, corrected, first]
    assert entries[-1].elements.last().method == "Discussion"
    assert entries[-2].elements.last().method == "Interview"
    assert [item.revision for item in entries] == [5, 4, 3, 2, 1]
    events = events_for(first)
    assert [e.reason for e in events] == ["", corrected.reason, "", void.reason, ""]
    assert [e.actor for e in events] == [lead, admin, lead, admin, lead]
    assert [e.after for e in events[:-1]] == [e.before for e in events[1:]]


def test_correction_can_move_back_to_the_preceding_result_but_no_further(lead, tech):
    first = assess(lead, tech)
    latest = services.reassess(
        actor=lead, **edit(first), **{**FACTS, "assessed_on": date(2024, 2, 2)}
    )
    corrected = services.correct_assessment(
        actor=lead, **edit(latest), reason="Wrong month", **FACTS
    )
    assert corrected.assessed_on == DAY
    with pytest.raises(ValidationError, match="previous"):
        services.correct_assessment(
            actor=lead,
            **edit(corrected),
            reason="Earlier date",
            **{**FACTS, "assessed_on": date(2024, 1, 30), "elements": FACTS["elements"][:1]},
        )


def test_grant_withdrawal_regrant_are_independent_and_keep_named_decision_makers(lead, tech, admin):
    roles = set(tech.groups.all())
    first = grant(lead, tech, task=f" {AREA} ")
    assert first.record.task == AREA and first.authorizer == GRANT["authorizer"]
    assert first.recorded_by == lead and first.active
    with pytest.raises(ValidationError, match="already"):
        grant(lead, tech, task=AREA.upper())
    with pytest.raises(ValidationError, match="active"):
        services.regrant_authorization(actor=lead, **edit(first), **GRANT)
    for invalid in (
        {"withdrawn_on": DAY - timedelta(days=1)},
        {"reason": " "},
        {"withdrawn_by": ""},
    ):
        with pytest.raises(ValidationError):
            services.withdraw_authorization(actor=admin, **edit(first), **{**WITHDRAW, **invalid})
    ended = services.withdraw_authorization(actor=admin, **edit(first), **WITHDRAW)
    assert ended.revision == 2 and not ended.active
    assert ended.withdrawal.recorded_by == admin
    assert ended.withdrawal.withdrawn_by == WITHDRAW["withdrawn_by"]
    with pytest.raises(ValidationError, match="changed"):
        services.withdraw_authorization(actor=lead, **edit(first), **WITHDRAW)
    with pytest.raises(ValidationError, match="already"):
        services.withdraw_authorization(actor=lead, **edit(ended), **WITHDRAW)
    with pytest.raises(ValidationError, match="later"):
        services.regrant_authorization(actor=lead, **edit(ended), **GRANT)
    new = services.regrant_authorization(
        actor=lead,
        **edit(ended),
        granted_on=ended.withdrawal.withdrawn_on,
        authorizer="Dana Example",
    )
    assert new.active and new.revision == 3
    assert selectors.authorizations(tech).get() == new
    assert list(selectors.authorization_history(lead, first.record_id)) == [new, ended]
    assert set(tech.groups.all()) == roles and not selectors.assessments(tech).exists()
    start, stop, restart = events_for(first)
    assert start.after == stop.before and stop.after == restart.before
    assert stop.after["withdrawal"] == ended.withdrawal.pk and stop.reason == WITHDRAW["reason"]


def test_invalid_entries_cannot_create_partial_records(lead, tech, portal, make_user):
    tomorrow = laboratory_today() + timedelta(days=1)
    for invalid in (
        {"area": " "},
        {"assessor": " "},
        {"assessor_role": ""},
        {"outcome": "unknown"},
        {"assessed_on": tomorrow},
        {"repeat_months": 0},
        {"repeat_months": 1201},
        {"repeat_months": True},
        {"repeat_months": 1.5},
        {"elements": []},
        {"elements": [ELEMENT] * (MAX_ELEMENTS + 1)},
        {"elements": [None]},
        {"elements": [ELEMENT, {**ELEMENT, "name": " shift LOG "}]},
        {"elements": [{**ELEMENT, "assessed_on": DAY + timedelta(days=1)}]},
        {"elements": [{**ELEMENT, "method": ""}]},
        {"elements": [{**ELEMENT, "name": ""}]},
    ):
        with pytest.raises(ValidationError):
            assess(lead, tech, **invalid)
    for invalid in ({"task": " "}, {"authorizer": ""}, {"granted_on": tomorrow}):
        with pytest.raises(ValidationError):
            grant(lead, tech, **invalid)
    machine = User.objects.create_user("worker", is_machine=True, is_active=False)
    for person in (portal, make_user("unassigned"), machine, None):
        for create in (grant, assess):
            with pytest.raises(ValidationError):
                create(lead, person)
    assert not AuthorizationRecord.objects.exists() and not AssessmentRecord.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="training.").exists()


def test_reads_and_writes_recheck_role_module_and_ownership(lead, admin, tech, portal, module_on):
    item = assess(lead, tech)
    task = grant(lead, tech)
    other_item = assess(lead, lead)
    other_task = grant(lead, lead)
    assert selectors.assessments(tech).get() == item
    assert selectors.authorizations(tech).get() == task
    assert selectors.assessments(lead).count() == selectors.authorizations(lead).count() == 2
    assert not selectors.assessment_history(tech, other_item.record_id)
    assert not selectors.authorization_history(tech, other_task.record_id)
    for user in (tech, portal):
        with pytest.raises(PermissionDenied):
            services.withdraw_authorization(actor=user, **edit(task), **WITHDRAW)
        with pytest.raises(PermissionDenied):
            services.reassess(actor=user, **edit(item), **FACTS)
        with pytest.raises(PermissionDenied):
            grant(user, tech)
    lead.groups.clear()
    for user in (lead, portal):
        for read in (selectors.assessments, selectors.authorizations):
            with pytest.raises(PermissionDenied):
                read(user)
    module_on.is_enabled = False
    module_on.save()
    for read in (selectors.assessments, selectors.authorizations):
        with pytest.raises(Http404):
            read(tech)
    with pytest.raises(Http404):
        services.reassess(actor=admin, **edit(item), **FACTS)
    with pytest.raises(Http404):
        grant(admin, tech)


def test_departed_staff_stay_on_file_but_cannot_receive_another_entry(tech, lead):
    first = assess(lead, tech)
    task = grant(lead, tech)
    User.objects.filter(pk=tech.pk).update(first_name="Renamed", is_active=False)
    corrected = services.correct_assessment(
        actor=lead, **edit(first), **FACTS, note="Revised", reason="Missing note"
    )
    assert corrected.name == first.name
    ended = services.withdraw_authorization(actor=lead, **edit(task), **WITHDRAW)
    assert selectors.authorizations(lead).get().name == task.name
    with pytest.raises(ValidationError, match="active staff"):
        services.reassess(actor=lead, **edit(corrected), **FACTS)
    with pytest.raises(ValidationError, match="active staff"):
        services.regrant_authorization(actor=lead, **edit(ended), **GRANT)
    with pytest.raises(PermissionDenied):
        selectors.assessments(tech)


def test_audit_failure_rolls_back_the_entire_change(lead, tech, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    task = grant(lead, tech)
    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError):
        assess(lead, tech)
    with pytest.raises(RuntimeError):
        services.withdraw_authorization(actor=lead, **edit(task), **WITHDRAW)
    assert not AssessmentRecord.objects.exists() and not AssessmentElement.objects.exists()
    assert not Withdrawal.objects.exists()


def test_postgres_immutability_element_seal_and_entry_order(lead, tech):
    first = assess(lead, tech)
    task = grant(lead, tech)
    with pytest.raises(DatabaseError, match="additional"), transaction.atomic():
        AssessmentElement.objects.create(assessment=first, **{**ELEMENT, "name": "Another"})
    with pytest.raises(DatabaseError, match="Incomplete"), transaction.atomic():
        first.pk, first.number = None, 2
        first.save(force_insert=True)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS training_elements IMMEDIATE")
    with pytest.raises(DatabaseError, match="sequence"), transaction.atomic():
        first.pk, first.number = None, 3
        first.save(force_insert=True)
    with pytest.raises(DatabaseError, match="sequence"), transaction.atomic():
        duplicate = Authorization.objects.get(pk=task.pk)
        duplicate.pk, duplicate.number = None, 2
        duplicate.save(force_insert=True)
    with pytest.raises(DatabaseError, match="date"), transaction.atomic():
        Withdrawal.objects.create(
            authorization_id=task.pk,
            recorded_by=lead,
            recorded_name="Lead",
            **{**WITHDRAW, "withdrawn_on": DAY - timedelta(days=1)},
        )
    services.withdraw_authorization(actor=lead, **edit(task), **WITHDRAW)
    for model in (
        AssessmentRecord,
        Assessment,
        AssessmentElement,
        AuthorizationRecord,
        Authorization,
        Withdrawal,
    ):
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            model.objects.update(id=1234567)
        with (
            pytest.raises(DatabaseError, match="append-only"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"DELETE FROM {connection.ops.quote_name(model._meta.db_table)}")


@pytest.mark.django_db(transaction=True)
def test_one_concurrent_grant_and_one_concurrent_assessment_change(lead, tech, admin):
    def race(left, right):
        barrier = Barrier(2)

        def start(action):
            def work():
                barrier.wait(timeout=10)
                return action()

            return in_thread(work)

        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(start(action)) for action in (left, right)]
            return [outcome(future) for future in futures]

    grants = race(lambda: grant(lead, tech), lambda: grant(admin, tech, task=AREA.upper()))
    assert sum(isinstance(r, ValidationError) for r in grants) == 1, grants
    assert sum(isinstance(r, Authorization) for r in grants) == 1, grants
    task = Authorization.objects.get()
    ends = race(
        lambda: services.withdraw_authorization(actor=lead, **edit(task), **WITHDRAW),
        lambda: services.withdraw_authorization(actor=admin, **edit(task), **WITHDRAW),
    )
    assert sum(isinstance(r, ValidationError) for r in ends) == 1, ends
    assert Withdrawal.objects.count() == 1 and len(events_for(task)) == 2
    item = assess(lead, tech)
    changes = race(
        lambda: services.reassess(actor=admin, **edit(item), **FACTS),
        lambda: services.void_assessment(actor=lead, **edit(item), reason="Wrong area"),
    )
    assert sum(isinstance(r, ValidationError) for r in changes) == 1, changes
    assert Assessment.objects.count() == len(events_for(item)) == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("role", ["manager", "subject"])
def test_changes_wait_for_staff_access_and_recheck_it(lead, tech, monkeypatch, role):
    item = assess(lead, tech)
    account = lead if role == "manager" else tech
    entered = Event()
    share = services.share_access

    def entering(ids):
        entered.set()
        return share(ids)

    monkeypatch.setattr(services, "share_access", entering)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            close_access([account.pk])
            account.groups.clear()
            future = pool.submit(
                in_thread(lambda: services.reassess(actor=lead, **edit(item), **FACTS))
            )
            assert entered.wait(timeout=10)
        refusal = outcome(future)
    assert isinstance(refusal, PermissionDenied if role == "manager" else ValidationError)
    assert Assessment.objects.count() == len(events_for(item)) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("create", [assess, grant])
def test_migration_refuses_to_remove_stored_history(lead, tech, create):
    item = create(lead, tech)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="Cannot reverse training 0002"):
            MigrationExecutor(connection).migrate([("training", "0001_initial")])
    finally:
        # Empty later migrations may have reversed before reaching the populated table.
        MigrationExecutor(connection).migrate(latest)
    assert type(item).objects.get() == item
