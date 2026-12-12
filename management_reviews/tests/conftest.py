"""Common synthetic people and switch for management review tests."""

import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from core.models import LabModule


@pytest.fixture(autouse=True)
def quick_password_hasher(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def module_on(db):
    return LabModule.objects.create(key="management_reviews", is_enabled=True, revision=1)


@pytest.fixture
def make_user(db):
    def make(username, role=None, **kwargs):
        kwargs.setdefault("email", f"{username}@example.invalid")
        account = User.objects.create_user(username=username, **kwargs)
        if role:
            account.groups.add(Group.objects.get_or_create(name=role)[0])
        return account

    return make


@pytest.fixture
def lead(make_user):
    return make_user("review_lead", "supervisor")


@pytest.fixture
def admin(make_user):
    return make_user("review_admin", "admin")


@pytest.fixture
def tech(make_user):
    return make_user("review_tech", "technical")
