"""Synthetic supervisors and records for the optional continuity module."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone

from accounts.models import User
from continuity import services
from continuity.models import Kind
from core.models import LabModule


@pytest.fixture
def continuity_enabled(db):
    return LabModule.objects.create(key="continuity", is_enabled=True, revision=1)


@pytest.fixture
def make_user(db):
    def make(username, role=None, **kwargs):
        kwargs.setdefault("email", f"{username}@example.invalid")
        user = User.objects.create_user(username=username, **kwargs)
        if role:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


@pytest.fixture
def manager(make_user):
    return make_user("continuity_manager", "supervisor")


@pytest.fixture
def disruption(continuity_enabled, manager):
    return services.create(
        actor=manager,
        title="Dispatch phone outage",
        kind=Kind.OUTAGE,
        started_at=(timezone.now() - timedelta(hours=2)).replace(second=0, microsecond=0),
        affected="Calls to the dispatch desk.",
        actions="Used the office phone.",
    )


@pytest.fixture
def exercise(continuity_enabled, manager):
    return services.record_exercise(
        actor=manager,
        occurred_on=timezone.localdate(timezone=timezone.get_default_timezone())
        - timedelta(days=1),
        scenario="Desk rota exercise",
        lessons="Keep a second copy of the rota.",
    )
