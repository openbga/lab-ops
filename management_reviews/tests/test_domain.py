"""Access, calendar boundaries, attribution and competing meeting or assignment changes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from accounts.models import User
from clients.models import Client
from core.models import AuditEvent, RecordRevision
from core.modules import ModuleOff
from desk.story import happened_at
from jobs.actor import system_account
from locations.models import Region
from management_reviews import selectors, services
from management_reviews.models import Action, Review
from nonconformance.tests.test_review_trends_round3_writers import (
    background,
    wait_for_database_lock,
)
from region_access.models import RegionGrant, RegionPolicy

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

MEETING = {
    "title": "Client services meeting",
    "held_on": date(2025, 2, 1),
    "starts_on": date(2025, 1, 1),
    "ends_on": date(2025, 1, 31),
    "participants": "Office manager and service lead",
    "minutes": "A shared directory would help with handovers.",
    "decisions": "Agree a date to circulate the directory.",
}
DAY = timedelta(days=1)
REASON = "The office manager clarified the notes."


@pytest.fixture
def review(lead):
    return services.create_review(actor=lead, **MEETING)


def correct(actor, review, **changes):
    details = {**MEETING, "reason": REASON, "expected_revision": review.revision}
    return services.update_review(actor=actor, review=review, **(details | changes))


def assign(actor, review, owner, **changes):
    details = {
        "description": "Confirm the office directory date.",
        "due_on": review.held_on,
        "expected_revision": review.revision,
    }
    return services.add_action(actor=actor, review=review, owner=owner, **(details | changes))


@pytest.fixture
def action(lead, review, tech):
    return assign(lead, review, tech)


def edit(actor, action, **changes):
    details = {
        "description": action.description,
        "owner": action.owner,
        "due_on": action.due_on,
        "expected_revision": action.revision,
        "reason": REASON,
    }
    return services.update_action(actor=actor, action=action, **(details | changes))


def finish(actor, action, **changes):
    details = {"expected_revision": action.revision, "outcome": "Circulate on Monday."}
    return services.complete_action(actor=actor, action=action, **(details | changes))


def withdraw(actor, action, reason=REASON):
    return services.withdraw_action(
        actor=actor, action=action, expected_revision=action.revision, reason=reason
    )


def test_only_current_human_staff_can_hold_actions(make_user, lead, tech, review, action):
    portal = make_user("portal", "admin", client=Client.objects.create(name="Example office"))
    machine = system_account()
    machine.groups.add(*lead.groups.all())
    User.objects.filter(pk=machine.pk).update(is_active=True)
    pending = selectors.visible_actions(tech)
    User.objects.filter(pk=tech.pk).update(is_active=False)
    assert not pending.exists()
    for user in (
        tech,
        portal,
        machine,
        make_user("assistant", "admin", is_machine=True, is_active=False),
        make_user("no_role", is_superuser=True),
    ):
        assert not selectors.can_manage(user)
        with pytest.raises(PermissionDenied):
            selectors.visible_actions(user)
        with pytest.raises(PermissionDenied):
            services.create_review(actor=user, **MEETING)
        with pytest.raises(PermissionDenied):
            finish(user, action)
        with pytest.raises(ValidationError, match="owner"):
            assign(lead, review, user)
    assert list(selectors.owners()) == [lead]


def test_assignment_never_grants_review_or_other_action_access(lead, tech, admin, review, action):
    assigned = assign(admin, review, lead)
    reviews = selectors.visible_reviews(lead)
    actions = selectors.visible_actions(lead)
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(
        user=lead, region=Region.objects.create(name="East"), granted_by=admin
    )
    every = RegionGrant.objects.create(user=admin, granted_by=admin)
    assert not reviews.exists()
    assert list(actions) == [assigned]
    assert set(selectors.visible_actions(admin)) == {action, assigned}
    for user in (tech, lead):
        with pytest.raises(PermissionDenied):
            selectors.visible_reviews(user)
        with pytest.raises(PermissionDenied):
            correct(user, review, title="Updated")
        with pytest.raises(PermissionDenied):
            assign(user, review, user)
        with pytest.raises(PermissionDenied):
            edit(user, action, owner=user)
        with pytest.raises(PermissionDenied):
            withdraw(user, action)
    with pytest.raises(PermissionDenied):
        finish(lead, action)
    assert finish(lead, assigned).completed_by == lead
    every.ends_at = timezone.now() - DAY
    every.save()
    with pytest.raises(PermissionDenied):
        assign(admin, review, admin)


def test_disabled_switch_also_invalidates_pending_reads(module_on, review, lead, tech, action):
    reviews = selectors.visible_reviews(lead)
    actions = selectors.visible_actions(tech)
    module_on.is_enabled = False
    module_on.save()
    assert not reviews.exists() and not actions.exists() and not selectors.can_manage(lead)
    with pytest.raises(ModuleOff):
        selectors.visible_actions(tech)
    with pytest.raises(ModuleOff):
        selectors.visible_reviews(lead)
    with pytest.raises(ModuleOff):
        services.create_review(actor=lead, **MEETING)
    with pytest.raises(ModuleOff):
        finish(tech, action)
    with pytest.raises(ModuleOff):
        assign(lead, review, tech)


def test_deployment_calendar_and_required_meeting_fields(lead, settings):
    settings.TIME_ZONE = "America/New_York"
    with timezone.override("Asia/Tokyo"), happened_at(datetime(2025, 2, 2, 4, tzinfo=UTC)):
        day = MEETING["held_on"]
        for fields in (
            {"starts_on": day},
            {"ends_on": day + DAY},
            {"held_on": day + DAY},
            {"held_on": timezone.now()},
            {"starts_on": None},
            {"title": "x" * 161},
            {"participants": "\t"},
            {"minutes": "x" * 12001},
            {"decisions": " "},
        ):
            with pytest.raises(ValidationError):
                services.create_review(actor=lead, **(MEETING | fields))
        assert not Review.objects.exists()
        review = services.create_review(
            actor=lead, **(MEETING | {"starts_on": day, "ends_on": day})
        )
        assert review.created_by == lead and review.number == f"MR-{review.pk:06d}"


def test_independent_revisions_and_corrections(lead, review, tech, action):
    assert action.status == "Open" and action.review_number == review.number
    assert action.number == f"MRA-{action.pk:06d}"
    for fields in ({"due_on": review.held_on - DAY}, {"description": " "}, {"owner": None}):
        with pytest.raises(ValidationError):
            assign(lead, review, **({"owner": tech} | fields))
    with pytest.raises(ValidationError, match="held_on"):
        correct(lead, review, held_on=review.held_on + DAY)
    with pytest.raises(ValidationError, match="reason"):
        correct(lead, review, title="Updated", reason=" ")
    with pytest.raises(ValidationError, match="Change at least"):
        correct(lead, review)
    with pytest.raises(ValidationError, match="changed"):
        edit(lead, action, expected_revision=True)
    with pytest.raises(ValidationError, match="reason"):
        edit(lead, action, owner=lead, reason="")
    later = edit(lead, action, due_on=review.held_on + DAY)
    corrected = correct(lead, review, held_on=later.due_on)
    assert corrected.revision == later.revision == 2
    with pytest.raises(ValidationError, match="changed"):
        assign(lead, review, tech)
    with pytest.raises(ValidationError, match="changed"):
        finish(tech, action)
    with pytest.raises(ValidationError, match="due_on"):
        edit(lead, later, due_on=review.held_on)
    with pytest.raises(ValidationError, match="outcome"):
        finish(tech, later, outcome=" ")
    done = finish(tech, later)
    assert done.status == "Completed"
    with pytest.raises(PermissionDenied):
        finish(tech, done, outcome="Tuesday", reason=REASON)
    with pytest.raises(ValidationError, match="reason"):
        finish(lead, done, outcome="Tuesday")
    amended = finish(lead, done, outcome="Tuesday", reason=REASON)
    assert amended.completed_at == done.completed_at and amended.completed_by == tech
    with pytest.raises(ValidationError, match="open"):
        withdraw(lead, amended)
    with pytest.raises(ValidationError, match="open"):
        edit(lead, amended, owner=lead)


def test_withdrawal_is_final(lead, action):
    with pytest.raises(ValidationError, match="reason"):
        withdraw(lead, action, " ")
    closed = withdraw(lead, action)
    assert closed.status == "Withdrawn" and closed.withdrawal_reason == REASON
    assert closed.withdrawn_at and closed.withdrawn_by == lead
    event = AuditEvent.objects.get(action="management_action.withdrawn")
    assert event.reason == REASON and event.actor == lead
    with pytest.raises(ValidationError, match="open"):
        finish(lead, closed)
    with pytest.raises(ValidationError, match="open"):
        edit(lead, closed, owner=lead)


def test_missing_audit_rolls_back_completion(monkeypatch, tech, action):
    before = RecordRevision.objects.count()
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="No change event"):
        finish(tech, action)
    action.refresh_from_db()
    assert action.revision == 1 and action.status == "Open"
    assert RecordRevision.objects.count() == before


def test_database_keeps_identity_dates_and_final_actions(lead, tech, review, action):
    other = services.create_review(actor=lead, **MEETING)
    meetings = Review.objects.filter(pk=review.pk)
    actions = Action.objects.filter(pk=action.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        other.delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        actions.delete()
    for rows, change in (
        (meetings, {"created_by": tech}),
        (meetings, {"held_on": review.held_on + DAY}),
        (meetings, {"minutes": " "}),
        (meetings, {"revision": 3}),
        (actions, {"created_at": timezone.now()}),
        (actions, {"review": other}),
        (actions, {"due_on": review.held_on - DAY}),
        (actions, {"completed_by": lead}),
        (actions, {"revision": 1}),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            rows.update(**({"revision": 2} | change))
    done = finish(tech, action)
    for change in (
        {"owner": lead},
        {"completed_by": lead},
        {"completed_at": None, "completed_by": None, "outcome": ""},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            actions.update(revision=done.revision + 1, **change)
    closed = withdraw(lead, assign(lead, review, tech))
    with pytest.raises(DatabaseError), transaction.atomic():
        Action.objects.filter(pk=closed.pk).update(revision=3, withdrawal_reason="Replace")


def test_migration_cannot_remove_reviews(review):
    with pytest.raises(IrreversibleError, match="Management reviews"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("management_reviews", None)])
    review.refresh_from_db()


@pytest.mark.django_db(transaction=True)
def test_reassignment_takes_effect_before_a_waiting_completion(lead, tech, action):
    queued_read = selectors.visible_actions(tech)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            edit(lead, action, owner=lead)
            waiting, pid = background(pool, lambda: finish(tech, action))
            wait_for_database_lock(pid)
        with pytest.raises(PermissionDenied):
            waiting.result(timeout=15)
    action.refresh_from_db()
    assert not queued_read.exists()
    assert action.status == "Open" and action.owner == lead and action.revision == 2


@pytest.mark.django_db(transaction=True)
def test_competing_close_requires_a_current_revision(lead, tech, action):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            finish(tech, action)
            waiting, pid = background(pool, lambda: withdraw(lead, action))
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="changed"):
            waiting.result(timeout=15)
    action.refresh_from_db()
    assert action.completed_by == tech and action.status == "Completed" and action.revision == 2
    assert not AuditEvent.objects.filter(action="management_action.withdrawn").exists()


@pytest.mark.django_db(transaction=True)
def test_due_date_checked_against_corrected_meeting_date(lead, admin, review, tech):
    action = assign(lead, review, tech, due_on=review.held_on + DAY)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            correct(lead, review, held_on=review.held_on + DAY)
            waiting, pid = background(pool, lambda: edit(admin, action, due_on=review.held_on))
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="due_on"):
            waiting.result(timeout=15)
    action.refresh_from_db()
    assert action.due_on == action.review.held_on and action.revision == 1


@pytest.mark.django_db(transaction=True)
def test_role_removal_blocks_pending_assignment_and_completion(lead, tech, review, action):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            tech.groups.clear()
            assignment, _ = background(pool, lambda: assign(lead, review, tech))
            with pytest.raises(ValidationError, match="owner"):
                assignment.result(timeout=15)
            waiting, pid = background(pool, lambda: finish(tech, action))
            wait_for_database_lock(pid)
        with pytest.raises(PermissionDenied):
            waiting.result(timeout=15)
    assert review.actions.get().status == "Open"
