"""Fixtures for the internal audits tests: staff of each role, a portal account, the module
switched on, a team and a helper that plans an audit. All data is synthetic."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.utils import timezone

from accounts.models import User
from accounts.roles import AUDIT_CAPABILITY
from clients.models import Client
from core.models import LabModule
from internal_audits import services
from internal_audits.models import Audit
from teams.models import Team

PASSWORD = "test-password-729!"


@pytest.fixture(autouse=True)
def quick_password_hasher(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def make_user(db):
    def make(name, *roles, **extra):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


def grant_audit(user):
    """Give `user` Can conduct internal audits directly."""
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=AUDIT_CAPABILITY)
    )
    return user


@pytest.fixture
def modules_on(db):
    LabModule.objects.create(key="internal_audits", is_enabled=True, revision=1)
    LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)


@pytest.fixture
def sup(make_user):
    return make_user("sup", "supervisor")


@pytest.fixture
def sup2(make_user):
    return make_user("sup2", "supervisor")


@pytest.fixture
def aud(make_user):
    """Technical staff holding the capability."""
    return grant_audit(make_user("aud", "technical"))


@pytest.fixture
def aud2(make_user):
    return grant_audit(make_user("aud2", "client_services"))


@pytest.fixture
def tech(make_user):
    return make_user("tech", "technical")


@pytest.fixture
def agent(make_user):
    return make_user("agent", "client_services")


@pytest.fixture
def manager(make_user):
    return make_user("manager", "account_manager")


@pytest.fixture
def admin(make_user):
    return make_user("admin", "admin")


@pytest.fixture
def no_role(make_user):
    return make_user("norole")


@pytest.fixture
def portal(make_user, db):
    clinic = Client.objects.create(name="Example Clinic", account_number="EXCLIN")
    return make_user("clinic_portal", client=clinic)


@pytest.fixture
def team(db):
    return Team.objects.create(slug="receiving", name="Receiving")


def today():
    return timezone.localdate()


def tomorrow():
    return today() + timedelta(days=1)


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


PLAN = dict(
    title="Receiving area audit",
    areas="Sample receiving bench and cold room.",
    processes="Receipt and labelling.",
    requirements="SOP-TEST-001",
    criteria="Own procedures and ISO 15189 clause 5.4.",
)


@pytest.fixture
def plan_args(team, manager):
    return dict(
        **PLAN,
        planned_from=today(),
        planned_to=today() + timedelta(days=2),
        team=team,
        manager=manager,
    )


@pytest.fixture
def make_audit(modules_on, plan_args, sup):
    """Plan an audit: created by `sup`; lead `sup` unless given."""

    def make(lead=None, auditors=(), creator=None, **extra):
        return services.create_audit(
            actor=creator or sup,
            **{**plan_args, "lead": lead or sup, "auditors": list(auditors), **extra},
        )

    return make


def go(fn, actor, audit, **kwargs):
    """Call a service with the audit's current revision."""
    return fn(
        actor=actor,
        audit=audit,
        expected_revision=Audit.objects.get(pk=audit.pk).revision,
        **kwargs,
    )
