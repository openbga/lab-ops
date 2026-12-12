"""Fixtures for controlled documents tests: staff of each role, approvers, a portal account, a
team and the module switched on. All data is synthetic."""

import pytest
from django.contrib.auth.models import Group, Permission

from accounts.models import User
from attachments.inspection import inspect_bytes
from clients.models import Client
from core.models import LabModule
from documents.sample import text_pdf
from teams.models import Team

PASSWORD = "test-password-729!"
PDF = text_pdf(["SOP-CHEM-012 Glucose assay", "Synthetic test document."])


@pytest.fixture(autouse=True)
def quick_password_hasher(settings):
    """Synthetic accounts only: a fast hasher keeps the fixture accounts quick."""
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def grant(user, codename):
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=codename)
    )
    return User.objects.get(pk=user.pk)


@pytest.fixture
def make_user(db):
    def make(name, *roles, **extra):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


@pytest.fixture
def module_on(db):
    return LabModule.objects.create(key="documents", is_enabled=True, revision=1)


@pytest.fixture
def lead(make_user):
    return make_user("lead", "supervisor")


@pytest.fixture
def admin(make_user):
    return make_user("admin", "admin")


@pytest.fixture
def tech(make_user):
    return make_user("tech", "technical")


@pytest.fixture
def agent(make_user):
    return make_user("agent", "client_services")


@pytest.fixture
def no_role(make_user):
    return make_user("norole")


@pytest.fixture
def director(make_user):
    """A technical staff member who approves procedures (and nothing else)."""
    return grant(make_user("director", "technical"), "approve_procedures")


@pytest.fixture
def policy_approver(make_user):
    return grant(make_user("policyapprover", "client_services"), "approve_policies")


@pytest.fixture
def portal(make_user):
    clinic = Client.objects.create(name="Example Clinic", account_number="EXCLIN")
    return make_user("portal", client=clinic)


@pytest.fixture
def team(db):
    return Team.objects.create(slug="chemistry", name="Chemistry")


@pytest.fixture
def pdf():
    return inspect_bytes("glucose-assay.pdf", PDF)


def signed_submission(page, password=PASSWORD, *, reason=None):
    """Send the signature fields and the exact hidden inputs shown by this page."""
    form = page.context["form"]
    return {
        **{field.name: field.value() for field in form.hidden_fields()},
        "confirm_username": page.wsgi_request.user.username,
        "confirm_password": password,
        **({"reason": reason} if reason is not None else {}),
    }
