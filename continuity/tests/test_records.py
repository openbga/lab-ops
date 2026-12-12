"""Current scope, history and write ordering for both continuity registers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from client_notices.models import Notice
from client_notices.services import withdraw
from client_notices.tests.factories import post_notice
from clients.models import Client
from continuity import selectors, services
from continuity.models import Disruption, Exercise, Kind
from core import history
from core.models import AuditEvent, RecordRevision
from core.modules import ModuleOff
from locations.models import Region
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db

REASON = "Checked the office diary."


@pytest.fixture
def notice(manager, make_user, settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    office = Client.objects.create(name="Birch Office")
    make_user("office", client=office)
    return post_notice(manager, client=office)


def _edit(actor, row, **updates):
    details = {"expected_revision": row.revision, "reason": REASON} | updates
    if isinstance(row, Disruption):
        return services.edit(actor=actor, disruption=row, **details)
    return services.correct_exercise(actor=actor, exercise=row, **details)


def test_restore_and_correct_keep_the_original_record_and_historical_notice(
    manager, make_user, disruption, notice
):
    assert disruption.number == f"DIS-{disruption.pk:06d}"
    assert disruption.status == "Ongoing" and disruption.notice is None
    admin = make_user("admin", "admin")
    withdraw(manager, notice, reason="Hours changed.")
    assert selectors.notices(admin).get().status == "Withdrawn"
    restored = _edit(admin, disruption, notice=notice, ended_at=timezone.now())
    assert restored.status == "Restored" and restored.notice == notice
    corrected = _edit(manager, restored, kind=Kind.LIMITED, ended_at=None, notice=None)
    assert corrected.status == "Ongoing" and corrected.created_by == manager
    assert corrected.created_at == disruption.created_at
    saved = history.read_history(manager, "disruption", disruption.pk)
    assert not saved.incomplete and len(saved.revisions) == corrected.revision == 3
    assert saved.revisions[1].reason == REASON
    assert ("Client notice", notice.number, "") in {
        (change.field, change.before, change.after) for change in saved.compare(2, 3)
    }
    assert ("Outage", "Limited service") in {
        (change.before, change.after) for change in saved.compare(1, 3)
    }
    events = AuditEvent.objects.filter(object_type="continuity.disruption")
    assert list(events.values_list("actor_id", "action", "before", "after", "reason")) == [
        (manager.pk, "continuity.disruption_created", {}, {"revision": 1}, ""),
        (admin.pk, "continuity.disruption_edited", {"revision": 1}, {"revision": 2}, ""),
        (manager.pk, "continuity.disruption_edited", {"revision": 2}, {"revision": 3}, ""),
    ]


def test_exercise_history_is_independent_and_preserves_the_original_lessons(
    exercise, manager, make_user
):
    assert exercise.number == f"EXR-{exercise.pk:06d}"
    admin = make_user("admin", "admin")
    changed = _edit(admin, exercise, lessons="  Print a second rota.  ")
    assert changed.created_by == manager and changed.created_at == exercise.created_at
    saved = history.read_history(admin, "continuity-exercise", exercise.pk)
    assert not saved.incomplete and len(saved.revisions) == changed.revision == 2
    assert saved.revisions[1].reason == REASON
    assert (exercise.lessons, "Print a second rota.") in {
        (change.before, change.after) for change in saved.compare(1, 2)
    }
    events = AuditEvent.objects.filter(object_type="continuity.exercise")
    assert list(events.values_list("actor_id", "action", "before", "after", "reason")) == [
        (manager.pk, "continuity.exercise_recorded", {}, {"revision": 1}, ""),
        (admin.pk, "continuity.exercise_corrected", {"revision": 1}, {"revision": 2}, ""),
    ]


def test_history_exports_recheck_access_and_leave_revisions_intact(
    client, manager, disruption, exercise, continuity_enabled
):
    client.force_login(manager)
    paths = []
    for family, row, text in (
        ("disruption", disruption, disruption.affected),
        ("continuity-exercise", exercise, exercise.lessons),
    ):
        path = reverse("record_history:csv", args=[family, row.pk])
        paths.append(path)
        result = client.post(path)
        assert result.status_code == 200
        assert text.encode() in b"".join(result.streaming_content)
        assert len(history.read_history(manager, family, row.pk).revisions) == 1

    continuity_enabled.is_enabled = False
    continuity_enabled.save()
    for path in paths:
        assert client.post(path).status_code == 404
    continuity_enabled.is_enabled = True
    continuity_enabled.save()
    manager.groups.clear()
    for path in paths:
        assert client.post(path).status_code == 404
    assert AuditEvent.objects.filter(action="record_history.exported").count() == 2


def test_checks_start_and_end_as_instants_across_clock_changes(manager, continuity_enabled):
    zone = ZoneInfo("America/New_York")
    earlier = datetime(2024, 11, 3, 1, 50, tzinfo=zone)
    later = datetime(2024, 11, 3, 1, 10, tzinfo=zone, fold=1)
    row = services.create(
        actor=manager,
        title="Reduced service desk hours",
        kind=Kind.LIMITED,
        started_at=earlier,
        ended_at=later,
        affected="The dispatch desk.",
        actions="Recorded the revised hours.",
    )
    assert row.ended_at - row.started_at == timedelta(minutes=20)
    with pytest.raises(ValidationError, match="ended_at"):
        _edit(manager, row, started_at=later, ended_at=earlier)
    with pytest.raises(ValidationError, match="started_at"):
        _edit(manager, row, started_at=datetime(2024, 3, 10, 2, 20, tzinfo=zone))


def test_exercise_uses_laboratory_day(manager, continuity_enabled, settings, monkeypatch):
    settings.TIME_ZONE = "America/New_York"
    now = datetime(2025, 1, 3, 1, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: now)
    with timezone.override("UTC"):
        row = services.record_exercise(
            actor=manager,
            occurred_on=date(2025, 1, 2),
            scenario="Desk rota exercise",
            lessons="Print a second rota.",
        )
        with pytest.raises(ValidationError, match="occurred_on"):
            _edit(manager, row, occurred_on=now.date())


def test_reject_invalid_values_and_unchanged_edits(manager, disruption, exercise):
    future = timezone.now() + timedelta(days=3)
    for field, value in (
        ("title", " "),
        ("title", "x" * 161),
        ("affected", ""),
        ("actions", "\0"),
        ("actions", "a" * 2001),
        ("kind", "other"),
        ("started_at", future),
        ("started_at", None),
        ("started_at", datetime(2025, 1, 3)),
        ("started_at", datetime.min.replace(tzinfo=ZoneInfo("Asia/Tokyo"))),
        ("ended_at", disruption.started_at),
        ("ended_at", future),
        ("notice", Notice()),
        ("notice", Notice(pk=2**62)),
        ("notice", exercise),
    ):
        with pytest.raises(ValidationError, match=field):
            _edit(manager, disruption, **{field: value})
    for field, value in (
        ("occurred_on", future.date()),
        ("occurred_on", timezone.now()),
        ("scenario", "x" * 1001),
        ("lessons", " "),
    ):
        with pytest.raises(ValidationError, match=field):
            _edit(manager, exercise, **{field: value})
    for row in (disruption, exercise):
        with pytest.raises(ValidationError, match="Change at least"):
            _edit(manager, row)
        with pytest.raises(ValidationError, match="reason"):
            _edit(manager, row, reason=" ")
        with pytest.raises(ValidationError, match="changed"):
            _edit(manager, row, expected_revision=True)
    assert AuditEvent.objects.filter(action__startswith="continuity.").count() == 2


def test_forbidden_accounts_cannot_read_history_or_change_records(
    manager, make_user, disruption, exercise, notice
):
    for actor in (
        make_user("portal", "admin", client=Client.objects.create(name="West Office")),
        make_user("inactive", "supervisor", is_active=False),
        make_user("staff", "technical"),
        make_user("owner", is_superuser=True, is_staff=True),
        make_user("system", "admin", is_machine=True, is_active=False),
    ):
        assert not selectors.can_manage(actor)
        assert not any(rows.exists() for rows in _queries(actor))
        for family, row in (("disruption", disruption), ("continuity-exercise", exercise)):
            with pytest.raises(Http404):
                history.read_history(actor, family, row.pk)
            with pytest.raises(PermissionDenied):
                _edit(actor, row)


def _queries(actor):
    return selectors.disruptions(actor), selectors.exercises(actor), selectors.notices(actor)


def test_queries_recheck_regions_role_and_module_at_evaluation(
    manager, make_user, disruption, exercise, notice, continuity_enabled
):
    admin = make_user("admin", "admin")
    pending = _queries(manager)
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(
        user=manager, region=Region.objects.create(name="East"), granted_by=admin
    )
    assert not any(rows.exists() for rows in pending)
    with pytest.raises(PermissionDenied):
        _edit(manager, disruption, notice=notice)
    RegionGrant.objects.create(user=manager, region=None, granted_by=admin)
    assert tuple(rows.get() for rows in _queries(manager)) == (disruption, exercise, notice)
    pending = _queries(manager)
    manager.groups.clear()
    assert not any(rows.exists() for rows in pending)
    with pytest.raises(PermissionDenied):
        _edit(manager, exercise, scenario="Other rota")
    RegionGrant.objects.create(user=admin, region=None, granted_by=admin)
    pending = _queries(admin)
    continuity_enabled.is_enabled = False
    continuity_enabled.save()
    assert not any(rows.exists() for rows in pending)
    assert not selectors.can_manage(admin)
    for family, row in (("disruption", disruption), ("continuity-exercise", exercise)):
        with pytest.raises(Http404):
            history.read_history(admin, family, row.pk)
        with pytest.raises(ModuleOff):
            _edit(admin, row)


def test_missing_event_rolls_back_each_record(manager, disruption, exercise, monkeypatch):
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="No change event"):
        _edit(manager, disruption, actions="Used a second phone.")
    with pytest.raises(RuntimeError, match="No change event"):
        _edit(manager, exercise, lessons="Print a second rota.")
    assert Disruption.objects.get().actions == disruption.actions
    assert Exercise.objects.get().lessons == exercise.lessons
    assert not RecordRevision.objects.filter(number=2).exists()


def test_database_preserves_authorship_and_requires_history(disruption, exercise, make_user):
    other = make_user("other", "admin")
    for rows in (Disruption.objects.all(), Exercise.objects.all()):
        with pytest.raises(DatabaseError, match="Keep disruptions"), transaction.atomic():
            rows.delete()
        with pytest.raises(DatabaseError, match="revision"), transaction.atomic():
            rows.update(revision=3)
        with pytest.raises(DatabaseError, match="original record"), transaction.atomic():
            rows.update(revision=2, created_by=other)
        with pytest.raises(DatabaseError, match="Missing continuity history"), transaction.atomic():
            rows.update(revision=2)
            connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
    with pytest.raises(DatabaseError, match="continuity_disruption_times"), transaction.atomic():
        Disruption.objects.update(revision=2, ended_at=disruption.started_at)


@pytest.mark.django_db(transaction=True)
def test_simultaneous_edits_commit_one_revision(disruption, manager, make_user):
    ready = Barrier(2)
    admin = make_user("admin", "admin")

    def submit(actor):
        try:
            ready.wait(timeout=10)
            _edit(actor, disruption, actions=f"Called {actor.username}.")
            return actor.pk
        except ValidationError as exc:
            assert "changed" in str(exc)
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(submit, (manager, admin), timeout=20))
    event = AuditEvent.objects.get(action="continuity.disruption_edited")
    assert set(results) == {event.actor_id, None}
    disruption.refresh_from_db()
    assert disruption.actions == f"Called {event.actor.username}."
    assert disruption.revision == 2
    saved = RecordRevision.objects.get(family="disruption", record_id=disruption.pk, number=2)
    assert saved.event_ids == [event.pk]
