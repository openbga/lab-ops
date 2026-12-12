# ruff: noqa: F811
import pytest

from desk.tests.conftest import (  # noqa: F401
    agent,
    category,
    clinic,
    clinic_portal,
    group,
    join,
    make_user,
    privacy_category,
    quality,
)
from desk.tests.test_contract import new_request
from request_forms.models import RequestTemplate


@pytest.fixture
def admin(make_user):
    return make_user("task_admin", "admin")


@pytest.fixture
def ticket(admin, category):
    return new_request(
        admin, category, subject="Update billing address", first_entry_body="See request"
    )


@pytest.fixture
def template(category):
    return RequestTemplate.objects.create(key="address", name="Address change", category=category)
