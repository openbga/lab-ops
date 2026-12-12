"""Synthetic staff and optional equipment module."""

import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from core.models import LabModule
from equipment import services


@pytest.fixture
def equipment_enabled(db):
    return LabModule.objects.create(key="equipment", is_enabled=True, revision=1)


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
    return make_user("equipment_manager", "supervisor")


@pytest.fixture
def custodian(make_user):
    return make_user("equipment_custodian", "technical")


@pytest.fixture
def asset(equipment_enabled, manager, custodian):
    return services.create(actor=manager, tag="DISP-01", name="Dispatch scale", custodian=custodian)
