"""The staff record, composer transaction, history guards and resolution rule."""

from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from core.models import AuditEvent
from desk import services as desk
from desk.models import EntryKind, ServiceRequest, Status
from desk.tests import conftest as fixtures
from desk.tests.test_contract import new_request
from desk.tests.test_review_assignment_lock_order_verify3 import Held, Session
from locations.models import PerformingLaboratory
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory
from work_time import policy, services
from work_time.models import TimeEntry, TimePolicy

pytestmark = pytest.mark.django_db
DAY = date(2024, 2, 29)

agent = fixtures.agent
make_user = fixtures.make_user
group = fixtures.group
category = fixtures.category
clinic = fixtures.clinic
clinic_portal = fixtures.clinic_portal
quality = fixtures.quality
privacy_category = fixtures.privacy_category


@pytest.fixture
def admin(make_user):
    return make_user("time_admin", "admin")


@pytest.fixture
def ticket(agent, category):
    return new_request(agent, category)


def record(ticket, actor, minutes=12, **overrides):
    data = dict(worked_on=DAY, expected_revision=ticket.revision, work_note=" Staff work ")
    return services.record(ticket=ticket, actor=actor, minutes=minutes, **(data | overrides))


def correct(row, actor, minutes=5, **overrides):
    data = dict(
        ticket=row.ticket,
        worked_on=DAY,
        expected_revision=row.ticket.revision,
        reason=" Correct the estimate ",
    )
    return services.correct(actor=actor, record_id=row.pk, minutes=minutes, **(data | overrides))


def resolve(ticket, actor):
    return desk.change_status(
        request=ticket,
        actor=actor,
        expected_revision=ticket.revision,
        status=Status.RESOLVED,
        summary="Confirmed.",
    )


def require(actor, mode="all", categories=(), revision=1, reason="Track support"):
    return policy.update(
        actor=actor,
        mode=mode,
        categories=categories,
        expected_revision=revision,
        reason=reason,
    )


def test_chain_preserves_worker_and_audits_only_pointers(ticket, agent, admin, make_user):
    first = record(ticket, agent, 1440)
    assert first.person == first.actor == agent
    assert first.work_note == "Staff work" and first.recorded_at
    with pytest.raises(ValidationError, match="changed"):
        record(ticket, agent)
    with pytest.raises(PermissionDenied):
        correct(first, make_user("other", "technical"))
    with pytest.raises(ValidationError, match="why"):
        correct(first, agent, reason="  ")
    second = correct(first, admin, 0)
    assert second.person == agent and second.actor == admin
    assert second.replaces == first and second.reason == "Correct the estimate"
    with pytest.raises(ValidationError, match="already"):
        correct(first, agent, expected_revision=second.ticket.revision)
    third = correct(second, agent, 1)
    assert third.replaces == second and third.person == agent
    assert list(ticket.time_entries.filter(correction=None)) == [third]
    original_update = ticket.updated_at
    ticket.refresh_from_db()
    assert ticket.revision == 4 and ticket.updated_at == original_update
    assert ticket.entries.count() == 2
    events = AuditEvent.objects.filter(action__startswith="request.time_")
    assert list(events.values_list("actor", "action", "before", "after", "reason")) == [
        (agent.pk, "request.time_recorded", {}, {"time_entry_id": first.pk}, ""),
        (
            admin.pk,
            "request.time_corrected",
            {"time_entry_id": first.pk},
            {"time_entry_id": second.pk},
            "",
        ),
        (
            agent.pk,
            "request.time_corrected",
            {"time_entry_id": second.pk},
            {"time_entry_id": third.pk},
            "",
        ),
    ]


def test_scope_is_rechecked_and_record_is_bound_to_ticket(ticket, admin, agent, privacy_category):
    private = new_request(admin, privacy_category)
    first = record(private, admin)
    with pytest.raises(ServiceRequest.DoesNotExist):
        record(private, agent)
    with pytest.raises(TimeEntry.DoesNotExist):
        correct(first, admin, ticket=ticket, expected_revision=ticket.revision)
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(ServiceRequest.DoesNotExist):
        correct(first, admin)
    assert TimeEntry.objects.count() == 1


@pytest.mark.parametrize("invalid", [True, 1.5, "2", -1, 0, 1441])
def test_whole_minutes(ticket, agent, invalid):
    with pytest.raises(ValidationError, match="minutes"):
        record(ticket, agent, invalid)
    assert not TimeEntry.objects.exists()


def test_work_date_uses_performing_laboratory_day(ticket, agent, settings):
    settings.TIME_ZONE = "UTC"
    ticket.laboratory.timezone = "America/Los_Angeles"
    ticket.laboratory.save()
    instant = datetime(2024, 3, 1, 1, tzinfo=UTC)
    with patch.object(timezone, "now", return_value=instant), timezone.override("Asia/Tokyo"):
        assert services.work_zone(ticket) == "UTC"
        assert services.today(ticket) == instant.date()
        PerformingLaboratory.objects.create(name="Other", code="OTHER")
        assert services.work_zone(ticket) == "America/Los_Angeles"
        assert services.today(ticket) == DAY
        for invalid in (instant, instant.date(), None, "2024-02-29"):
            with pytest.raises(ValidationError, match="worked_on"):
                record(ticket, agent, worked_on=invalid)
        assert record(ticket, agent).worked_on == DAY


@pytest.mark.parametrize("kind", [EntryKind.NOTE, EntryKind.REPLY, EntryKind.CONTACT])
def test_composer_commits_once_and_preserves_link(ticket, agent, admin, kind):
    contact = None
    if kind == EntryKind.CONTACT:
        contact = {"direction": "to_client", "channel": "phone", "outcome": "spoke_with"}
    entry = desk.add_entry(
        actor=agent,
        request=ticket,
        kind=kind,
        contact=contact,
        body="Confirmed.",
        expected_revision=ticket.revision,
        work_time={"minutes": 15, "worked_on": None, "work_note": "Staff work"},
    )
    row = TimeEntry.objects.get()
    assert row.entry == entry and row.worked_on == services.today(ticket)
    assert entry.body == "Confirmed." and row.ticket.revision == 2
    assert correct(row, admin).entry == entry


def test_portal_cannot_send_time(clinic_portal, category):
    ticket = new_request(
        clinic_portal, category, first_entry_kind=EntryKind.REPLY, channel="portal"
    )
    with pytest.raises(PermissionDenied):
        desk.add_entry(
            actor=clinic_portal,
            request=ticket,
            kind="reply",
            body="Check",
            expected_revision=ticket.revision,
            work_time={"worked_on": DAY, "minutes": 15},
        )
    with pytest.raises(PermissionDenied):
        record(ticket, clinic_portal)
    assert not TimeEntry.objects.exists()


def test_bad_time_or_audit_failure_rolls_back_entire_reply(ticket, agent):
    def compose(minutes):
        return desk.add_entry(
            actor=agent,
            request=ticket,
            kind="reply",
            body="Confirm",
            expected_revision=ticket.revision,
            work_time={"worked_on": DAY, "minutes": minutes},
            new_status=Status.WAITING_CLIENT,
        )

    before = AuditEvent.objects.count()
    with pytest.raises(ValidationError):
        compose(0)
    with (
        patch.object(services, "record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        compose(1)
    ticket.refresh_from_db()
    assert ticket.status == Status.OPEN and ticket.revision == 1
    assert ticket.entries.count() == 2 and not ticket.time_entries.exists()
    assert AuditEvent.objects.count() == before


def test_database_enforces_immutable_matching_corrections_and_links(ticket, admin, agent, category):
    first = record(ticket, agent)
    other = new_request(admin, category)
    row = TimeEntry.objects.filter(pk=first.pk)
    for mutate in (row.delete, lambda: row.update(work_note="Overwrite")):
        with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
            mutate()

    defaults = dict(actor=agent, ticket=ticket, person=agent, worked_on=DAY, minutes=20)
    correction = dict(replaces=first, reason="Recorded twice")
    for invalid in [
        {"minutes": 0},
        {"actor": admin},
        {"entry": other.entries.get(kind="note")},
        {**correction, "ticket": other},
        {**correction, "person": admin},
        {**correction, "entry": ticket.entries.get(kind="note")},
        {**correction, "reason": "   "},
    ]:
        with pytest.raises(DatabaseError), transaction.atomic():
            TimeEntry.objects.create(**(defaults | invalid))
    correct(first, agent)
    with pytest.raises(DatabaseError), transaction.atomic():
        TimeEntry.objects.create(**defaults, **correction)


def test_setting_needs_unrestricted_admin_current_revision_and_reason(agent, admin, ticket):
    assert not policy.required(ticket) and policy.current(admin).mode == "off"
    assert not TimePolicy.objects.exists()
    with pytest.raises(PermissionDenied):
        require(agent)
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(PermissionDenied):
        policy.current(admin)
    with pytest.raises(PermissionDenied):
        require(admin)
    RegionGrant.objects.create(user=admin, granted_by=admin, region=None)
    with pytest.raises(ValidationError, match="why"):
        require(admin, reason=" ")
    assert require(admin).revision == 2 and policy.required(ticket)
    with pytest.raises(ValidationError, match="changed"):
        require(admin, "off")
    assert require(admin, "off", revision=2).revision == 3
    assert not policy.required(ticket)


def test_retirement_keeps_the_requirement_on_existing_tickets(ticket, category, group, admin):
    for invalid in ([], [group]):
        with pytest.raises(ValidationError, match="categor"):
            require(admin, "selected", invalid)
    other = RequestCategory.objects.create(key="other", name="Other", parent=group)
    unselected = new_request(admin, other)
    require(admin, "selected", [category])
    event = AuditEvent.objects.get(action="work_time.policy_changed")
    assert event.after == {"mode": "selected", "categories": [category.pk]}
    assert event.reason == "Track support"
    category.is_active = False
    category.save()
    with pytest.raises(ValidationError, match="Record time"):
        resolve(ticket, admin)
    assert resolve(unselected, admin).status == Status.RESOLVED
    require(admin, "selected", [category, other], revision=2)
    require(admin, "selected", [other], revision=3)
    with pytest.raises(ValidationError, match="active"):
        require(admin, "selected", [category], revision=4)


def test_setting_and_selection_roll_back_with_audit_failure(ticket, admin, category):
    require(admin, "selected", [category])
    with (
        patch.object(policy, "record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        require(admin, "off", revision=2)
    assert policy.required(ticket)
    assert policy.current(admin).revision == 2


def test_only_current_positive_time_counts_at_resolution(
    ticket, agent, admin, django_assert_num_queries
):
    with django_assert_num_queries(2):  # Shared lock, then one policy check.
        services.ensure_resolvable(ticket)
    require(admin)
    cancelled = correct(record(ticket, agent), agent, 0)
    with pytest.raises(ValidationError, match="Record time"):
        resolve(cancelled.ticket, agent)
    active = correct(cancelled, agent, 1)
    with django_assert_num_queries(3):  # One existence check regardless of correction depth.
        services.ensure_resolvable(active.ticket)
    resolved = resolve(active.ticket, agent)
    cancelled = correct(active, admin, 0, expected_revision=resolved.revision)
    assert cancelled.ticket.status == Status.RESOLVED
    closed = desk.change_status(
        request=cancelled.ticket,
        actor=agent,
        expected_revision=cancelled.ticket.revision,
        status=Status.CLOSED,
    )
    assert record(closed, agent).ticket.status == Status.CLOSED


@pytest.mark.django_db(transaction=True)
def test_resolution_waits_for_first_setting_save(ticket, admin, agent):
    held = Held(lambda: require(admin))
    try:
        pending = Session(lambda: resolve(ticket, agent)).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "refused"
    assert "Record time" in str(pending.error)
    ticket.refresh_from_db()
    assert ticket.status == Status.OPEN


@pytest.mark.django_db(transaction=True)
def test_two_corrections_cannot_fork_the_chain(ticket, agent, admin):
    first = record(ticket, agent)
    held = Held(lambda: correct(first, admin))
    try:
        pending = Session(lambda: correct(first, agent)).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "refused"
    assert desk.STALE in str(pending.error)
    assert ticket.time_entries.count() == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("composer", [False, True])
def test_restricting_a_category_in_progress_excludes_the_writer(ticket, category, agent, composer):
    def write():
        if composer:
            return desk.add_entry(
                actor=agent,
                request=ticket,
                kind="note",
                body="Confirm",
                expected_revision=ticket.revision,
                work_time={"minutes": 5},
            )
        return record(ticket, agent)

    held = Held(lambda: RequestCategory.objects.filter(pk=category.pk).update(is_restricted=True))
    try:
        pending = Session(write).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "not found"
    assert not TimeEntry.objects.exists()
    assert ticket.entries.count() == 2
