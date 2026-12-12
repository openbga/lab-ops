"""An administrator's laboratory-wide schedule, including its first concurrent save."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections

from core.models import AuditEvent
from desk.tests.conftest import make_user  # noqa: F401
from due.models import ReminderPolicy
from due.policy import can_manage, current_policy, update_policy
from region_access.models import RegionGrant, RegionPolicy


@pytest.fixture
def admin(make_user):  # noqa: F811
    return make_user("schedule", "admin")


def change(actor, revision=1, ahead=5, repeat=2, reason="  Weekly review  "):
    return update_policy(
        actor=actor,
        expected_revision=revision,
        ahead_days=ahead,
        repeat_days=repeat,
        reason=reason,
    )


def test_default_enable_noop_stale_and_disable(admin):
    initial = current_policy(admin)
    assert not initial.enabled and initial.revision == 1
    assert not change(admin, ahead=None, repeat=None)
    assert not ReminderPolicy.objects.exists()
    assert change(admin, ahead=0)
    assert current_policy(admin).enabled
    events = AuditEvent.objects.filter(action="due.policy_changed")
    first = events.get()
    assert first.actor == admin and first.reason == "Weekly review"
    assert first.before == {"ahead_days": None, "repeat_days": None}
    assert first.after == {"ahead_days": 0, "repeat_days": 2}
    with pytest.raises(ValidationError, match="changed"):
        change(admin)
    assert not change(admin, revision=2, ahead=0)
    assert events.count() == 1 and current_policy(admin).revision == 2
    assert change(admin, revision=2, ahead=None, repeat=None)
    assert not current_policy(admin).enabled
    assert events.count() == 2


@pytest.mark.parametrize(
    "invalid",
    [
        {"reason": " "},
        {"reason": "x" * 4001},
        {"revision": True},
        {"ahead": True},
        {"ahead": -1},
        {"ahead": 366},
        {"ahead": None},
        {"repeat": None},
        {"repeat": 0},
        {"repeat": 2.5},
        {"repeat": 366},
    ],
)
def test_reject_invalid_schedule(admin, invalid):
    with pytest.raises(ValidationError):
        change(admin, **invalid)
    assert not ReminderPolicy.objects.exists()


def test_access_checked_for_read_and_write(admin, make_user):  # noqa: F811
    RegionPolicy.objects.create(is_enabled=True)
    for user in (admin, make_user("lead", "supervisor"), make_user("owner", is_superuser=True)):
        assert not can_manage(user)
        with pytest.raises(PermissionDenied):
            current_policy(user)
        with pytest.raises(PermissionDenied):
            change(user)
    RegionGrant.objects.create(user=admin, granted_by=admin)
    assert can_manage(admin)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        change(admin)
    assert not ReminderPolicy.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_first_edits_only_one_is_accepted(admin):
    start = Barrier(2, timeout=10)

    def edit(days):
        try:
            start.wait()
            return change(admin, ahead=days)
        except ValidationError as exc:
            assert "changed" in str(exc)
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(edit, [1, 3])) == [False, True]
    saved = current_policy(admin)
    assert saved.revision == 2
    assert (
        AuditEvent.objects.get(action="due.policy_changed").after["ahead_days"] == saved.ahead_days
    )
