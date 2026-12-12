"""Schedules, assignment scope, database guards and jobs competing with staff changes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from accounts.models import User
from checklists import records, schedule, selectors, services
from checklists.models import ChecklistRun, ChecklistTemplate, Frequency, ItemResult
from clients.models import Client
from core.models import AuditEvent, LabModule, RecordRevision
from core.modules import ModuleOff
from documents.services import create_document
from jobs.actor import system_account, system_account_id
from locations.models import PerformingLaboratory, Region
from nonconformance.tests.test_review_trends_round3_writers import (
    background,
    wait_for_database_lock,
)
from region_access.models import RegionGrant, RegionPolicy
from teams.models import Team, TeamMembership

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

FIRST = date(2024, 1, 31)
REASON = "The office has new opening hours."
DAY = timedelta(days=1)


def moment(day):
    return datetime(day.year, day.month, day.day, 12, tzinfo=UTC)


def create(lead, tech, **changes):
    values = dict(
        actor=lead,
        title="Dispatch desk opening",
        items=["Confirm cover", "Check callback queue"],
        frequency=Frequency.DAILY,
        first_due_on=FIRST,
        person=tech,
    )
    return services.create(**(values | changes))


def retire(lead, template, **changes):
    values = dict(actor=lead, template=template, expected_revision=template.revision, reason=REASON)
    return services.retire(**(values | changes))


def record(tech, run):
    return records.record_result(
        actor=tech, run=run, expected_revision=run.revision, position=1, outcome="done"
    )


@pytest.fixture
def team():
    return Team.objects.create(name="Office", slug="office")


@pytest.fixture
def template(lead, tech):
    return create(lead, tech)


@pytest.mark.parametrize(
    ("frequency", "first", "days"),
    [
        ("daily", FIRST, [FIRST, date(2024, 2, 1), date(2024, 2, 2)]),
        ("weekly", FIRST, [FIRST, date(2024, 2, 7), date(2024, 2, 14)]),
        ("monthly", FIRST, [FIRST, date(2024, 2, 29), date(2024, 3, 31), date(2024, 4, 30)]),
        (
            "monthly",
            date(2022, 12, 30),
            [date(2022, 12, 30), date(2023, 1, 30), date(2023, 2, 28), date(2023, 3, 30)],
        ),
    ],
)
def test_calendar_is_anchored_and_idempotent(lead, tech, frequency, first, days):
    template = create(lead, tech, frequency=frequency, first_due_on=first)
    assert not template.runs.exists()
    assert schedule.generate_runs(moment(first - DAY)) == {"created": 0, "busy": 0}
    assert system_account_id() is None
    assert schedule.generate_runs(moment(days[-1] - DAY))["created"] == len(days) - 1
    assert schedule.generate_runs(moment(days[-1]))["created"] == 1
    assert schedule.generate_runs(moment(days[-1]))["created"] == 0
    assert schedule.generate_runs(moment(first))["created"] == 0
    assert list(template.runs.values_list("due_on", flat=True)) == days
    actor = system_account()
    assert template.runs.filter(created_by=actor).count() == len(days)
    assert AuditEvent.objects.filter(actor=actor, action="checklists.run_created").count() == len(
        days
    )
    assert RecordRevision.objects.filter(family="checklist_run", number=1).count() == len(days)
    template.refresh_from_db()
    assert template.revision == 1


def test_batch_catches_up_through_disabled_dates_and_ignores_cancelled_work(
    template, lead, module_on, monkeypatch
):
    monkeypatch.setattr(schedule, "BATCH_SIZE", 2)
    schedule.generate_runs(moment(FIRST))
    records.cancel(actor=lead, run=template.runs.get(), expected_revision=1, reason=REASON)
    module_on.is_enabled = False
    module_on.save()
    now = moment(FIRST + 5 * DAY)
    assert schedule.generate_runs(now) == {"created": 0, "busy": 0}
    module_on.is_enabled = True
    module_on.save()
    assert [schedule.generate_runs(now)["created"] for _ in range(4)] == [2, 2, 1, 0]
    assert list(template.runs.values_list("due_on", flat=True)) == [
        FIRST + i * DAY for i in range(6)
    ]


def test_backlog_cannot_monopolize_batches(lead, tech, template, monkeypatch):
    monkeypatch.setattr(schedule, "BATCH_SIZE", 4)
    monkeypatch.setattr(schedule, "PER_TEMPLATE", 2)
    second = create(lead, tech)
    today = FIRST + 12 * DAY
    current = create(lead, tech, first_due_on=today)
    assert schedule.generate_runs(moment(today))["created"] == 4
    assert template.runs.count() == second.runs.count() == 2
    assert schedule.generate_runs(moment(today))["created"] == 4
    assert current.runs.get().due_on == today
    assert template.runs.count() == 4 and second.runs.count() == 3
    # Even with a single available slot, later batches reach every active schedule.
    monkeypatch.setattr(schedule, "BATCH_SIZE", 1)
    assert schedule.generate_runs(moment(today))["created"] == 1
    assert schedule.generate_runs(moment(today))["created"] == 1
    assert template.runs.count() == 5 and second.runs.count() == 4


def test_busy_scheduled_account_does_not_move_the_cursor(template, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(schedule, "system_account", lambda *, nowait: None)
        assert schedule.generate_runs(moment(FIRST)) == {"created": 0, "busy": 1}
    assert not template.runs.exists()
    assert schedule.generate_runs(moment(FIRST))["created"] == 1
    assert template.runs.get().due_on == FIRST


def test_deployment_midnight_wins_over_user_and_label_time_zones(lead, tech, settings):
    settings.TIME_ZONE = "America/New_York"
    lab = PerformingLaboratory.objects.create(name="Dispatch", code="D", timezone="Asia/Tokyo")
    t = create(lead, tech, first_due_on=date(2024, 3, 11), laboratory=lab)
    midnight = datetime(2024, 3, 11, 4, tzinfo=UTC)
    with timezone.override("Asia/Tokyo"):
        assert schedule.generate_runs(midnight - timedelta(seconds=1))["created"] == 0
        assert schedule.generate_runs(midnight)["created"] == 1
    assert t.runs.get().due_on == t.first_due_on


def test_retirement_leaves_runs_open_and_records_reason_privately(lead, tech, template):
    schedule.generate_runs(moment(FIRST))
    with pytest.raises(PermissionDenied):
        retire(tech, template)
    for values in ({"reason": "  "}, {"expected_revision": 2}, {"expected_revision": True}):
        with pytest.raises(ValidationError):
            retire(lead, template, **values)
    retired = retire(lead, template)
    assert retired.revision == 2 and retired.retired_by == lead
    with pytest.raises(ValidationError, match="retired"):
        retire(lead, retired)
    assert schedule.generate_runs(moment(FIRST + DAY))["created"] == 0
    assert record(tech, template.runs.get()).recorded_by == tech
    event = AuditEvent.objects.get(action="checklists.template_retired")
    assert event.actor == lead and not event.reason
    assert event.before == {"revision": 1} and event.after == {"revision": 2}
    revision = RecordRevision.objects.get(family="checklist_template", number=2)
    assert revision.reason == REASON and revision.event_ids == [event.pk]


def test_only_eligible_people_and_one_active_assignment(lead, tech, team, make_user):
    portal = make_user("customer", "admin", client=Client.objects.create(name="Example office"))
    automated = system_account()
    automated.groups.add(*lead.groups.all())
    User.objects.filter(pk=automated.pk).update(is_active=True)
    for account in (
        portal,
        automated,
        make_user("automatic", "admin", is_machine=True, is_active=False),
        make_user("inactive", "admin", is_active=False),
        make_user("owner", is_superuser=True),
    ):
        assert not selectors.can_manage(account)
        with pytest.raises(PermissionDenied):
            create(account, tech)
        with pytest.raises(ValidationError, match="person"):
            create(lead, account)
    assert set(selectors.people()) == {tech, lead}
    for changes in ({"person": None}, {"team": team}, {"team": team.pk, "person": None}):
        with pytest.raises(ValidationError):
            create(lead, tech, **changes)
    Team.objects.filter(pk=team.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="team"):
        create(lead, None, team=team)


def test_validate_schedule_and_preserve_label_order(lead, tech):
    for changes in (
        {"items": []},
        {"items": ["name", " Name "]},
        {"items": ["one\ntwo"]},
        {"items": [str(i) for i in range(101)]},
        {"items": ["a" * 201]},
        {"items": "a"},
        {"items": [None]},
        {"items": ["\x00"]},
        {"items": ["  "]},
        {"title": " "},
        {"title": "a" * 161},
        {"frequency": "once"},
        {"first_due_on": timezone.now()},
    ):
        with pytest.raises(ValidationError):
            create(lead, tech, **changes)
    assert not ChecklistTemplate.objects.exists()
    template = create(lead, tech, items=[" Last ", "First"])
    assert template.items == ["Last", "First"]


def test_documents_and_laboratory_are_rechecked_under_their_own_scope(lead, tech, team):
    module = LabModule.objects.create(key="documents", is_enabled=True)
    document = create_document(
        actor=lead, title="Dispatch desk rota", number="DOC-123", doc_type="policy", owner_team=team
    )
    lab = PerformingLaboratory.objects.create(name="Dispatch desk", code="DIS")
    template = create(lead, tech, document=document, laboratory=lab)
    assert template.document == document and selectors.documents(tech).get() == document
    pending = selectors.documents(tech)
    module.is_enabled = False
    module.save()
    assert not pending.exists() and not selectors.documents(lead).exists()
    with pytest.raises(ValidationError, match="documents"):
        create(lead, tech, document=document)
    PerformingLaboratory.objects.filter(pk=lab.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="laboratory"):
        create(lead, tech, laboratory=lab)
    assert document.number not in str(RecordRevision.objects.get(family="checklist_template").delta)


def test_live_scope_follows_memberships_grants_and_module(lead, tech, admin, team, module_on):
    membership = TeamMembership.objects.create(user=tech, team=team)
    a = create(lead, None, team=team)
    b = create(lead, lead)
    schedule.generate_runs(moment(FIRST))
    assert list(selectors.runs(tech)) == [a.runs.get()]
    pending = selectors.runs(tech)
    membership.delete()
    assert not pending.exists()
    with pytest.raises(PermissionDenied):
        record(tech, a.runs.get())
    TeamMembership.objects.create(user=tech, team=team)
    Team.objects.filter(pk=team.pk).update(is_active=False)
    assert not selectors.runs(tech).exists()
    manager_pending = selectors.templates(lead)
    runs_pending = selectors.runs(lead)
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(
        user=lead, region=Region.objects.create(name="East"), granted_by=admin
    )
    grant = RegionGrant.objects.create(user=admin, granted_by=admin)
    assert not manager_pending.exists() and list(runs_pending) == [b.runs.get()]
    assert selectors.runs(admin).count() == 2
    with pytest.raises(PermissionDenied):
        retire(lead, b)
    with pytest.raises(PermissionDenied):
        create(lead, tech)
    grant.ends_at = timezone.now() - DAY
    grant.save()
    assert not selectors.can_manage(admin)
    pending = selectors.runs(lead)
    module_on.is_enabled = False
    module_on.save()
    assert not pending.exists()
    with pytest.raises(ModuleOff):
        record(lead, b.runs.get())
    with pytest.raises(ModuleOff):
        create(admin, tech)


def test_missing_event_rolls_back_the_scheduled_batch(lead, template, monkeypatch):
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="No change event"):
        schedule.generate_runs(moment(FIRST + DAY))
    assert not template.runs.exists()
    with pytest.raises(RuntimeError, match="No change event"):
        retire(lead, template)
    template.refresh_from_db()
    assert not template.retired_at


def test_postgres_keeps_schedule_and_run_sequence(lead, tech, template):
    templates = ChecklistTemplate.objects.filter(pk=template.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        templates.delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        templates.update(
            revision=2,
            items=["Other"],
            retired_by=lead,
            retired_at=timezone.now(),
            retirement_reason=REASON,
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        ChecklistRun.objects.create(template=template, created_by=lead, due_on=FIRST + DAY)
    schedule.generate_runs(moment(FIRST))
    run = template.runs.get()
    with pytest.raises(DatabaseError), transaction.atomic():
        template.runs.update(due_on=FIRST + DAY, revision=2)
    with pytest.raises(DatabaseError), transaction.atomic():
        template.runs.all().delete()
    result = record(tech, run)
    for position in (0, 1, 3):
        with pytest.raises(DatabaseError), transaction.atomic():
            ItemResult.objects.create(run=run, position=position, outcome="done", recorded_by=tech)
    with pytest.raises(DatabaseError), transaction.atomic():
        ItemResult.objects.filter(pk=result.pk).update(comment="Replacement")
    with pytest.raises(DatabaseError), transaction.atomic():
        result.delete()
    retire(lead, template)
    with pytest.raises(DatabaseError), transaction.atomic():
        ChecklistRun.objects.create(template=template, created_by=lead, due_on=FIRST + DAY)


def test_migration_keeps_existing_checklists(template):
    with pytest.raises(IrreversibleError, match="Checklist templates"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("checklists", None)])
    template.refresh_from_db()


@pytest.mark.django_db(transaction=True)
def test_overlapping_job_skips_locked_template_and_resumes_in_order(lead, tech, template):
    other = create(lead, tech, frequency="monthly")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            schedule.generate_runs(moment(FIRST))
            # Both schedules are locked, even though the second job cannot see their runs.
            waiting, _ = background(pool, lambda: schedule.generate_runs(moment(FIRST + DAY)))
            assert waiting.result(timeout=15) == {"created": 0, "busy": 2}
    assert schedule.generate_runs(moment(FIRST + DAY)) == {"created": 1, "busy": 0}
    assert list(template.runs.values_list("due_on", flat=True)) == [FIRST, FIRST + DAY]
    assert other.runs.get().due_on == FIRST


@pytest.mark.django_db(transaction=True)
def test_retirement_wins_over_job_while_other_templates_proceed(lead, tech, template):
    other = create(lead, tech)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            retire(lead, template)
            waiting, _ = background(pool, lambda: schedule.generate_runs(moment(FIRST)))
            assert waiting.result(timeout=15) == {"created": 1, "busy": 1}
    assert schedule.generate_runs(moment(FIRST))["created"] == 0
    assert not template.runs.exists() and other.runs.count() == 1


@pytest.mark.django_db(transaction=True)
def test_disabling_waits_for_job_then_blocks_further_dates(template, module_on):
    def switch_off():
        LabModule.objects.filter(pk=module_on.pk).update(is_enabled=False)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            schedule.generate_runs(moment(FIRST))
            waiting, pid = background(pool, switch_off)
            wait_for_database_lock(pid)
        waiting.result(timeout=15)
    assert schedule.generate_runs(moment(FIRST + DAY))["created"] == 0
    assert template.runs.get().due_on == FIRST


@pytest.mark.django_db(transaction=True)
def test_team_deactivation_prevents_waiting_result(lead, tech, team):
    TeamMembership.objects.create(user=tech, team=team)
    template = create(lead, None, team=team)
    schedule.generate_runs(moment(FIRST))
    run = template.runs.get()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            Team.objects.filter(pk=team.pk).update(is_active=False)
            waiting, pid = background(pool, lambda: record(tech, run))
            wait_for_database_lock(pid)
        with pytest.raises(PermissionDenied):
            waiting.result(timeout=15)
    assert not run.results.exists()


@pytest.mark.django_db(transaction=True)
def test_role_loss_serializes_assignment_and_results(lead, tech, template):
    schedule.generate_runs(moment(FIRST))
    run = template.runs.get()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            tech.groups.clear()
            assigning, _ = background(pool, lambda: create(lead, tech))
            with pytest.raises(ValidationError, match="person"):
                assigning.result(timeout=15)
            waiting, pid = background(pool, lambda: record(tech, run))
            wait_for_database_lock(pid)
        with pytest.raises(PermissionDenied):
            waiting.result(timeout=15)
    assert not run.results.exists()


@pytest.mark.django_db(transaction=True)
def test_later_writer_must_reload_the_run(lead, tech, template):
    schedule.generate_runs(moment(FIRST))
    run = template.runs.get()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            record(tech, run)
            waiting, pid = background(pool, lambda: record(lead, run))
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="changed"):
            waiting.result(timeout=15)
    run.refresh_from_db()
    assert run.revision == 2 and run.results.get().recorded_by == tech
