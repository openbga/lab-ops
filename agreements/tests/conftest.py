"""Synthetic staff and parties for supplier and agreement records."""

import pytest

from agreements import suppliers
from agreements.models import Kind
from attachments.inspection import inspect_bytes
from clients.models import Client
from core.models import LabModule
from documents.sample import text_pdf
from documents.tests import conftest as fixtures

admin = fixtures.admin
lead = fixtures.lead
make_user = fixtures.make_user
quick_password_hasher = fixtures.quick_password_hasher
tech = fixtures.tech


@pytest.fixture
def module_on(db):
    return LabModule.objects.create(key="agreements", is_enabled=True, revision=1)


@pytest.fixture
def manager(make_user):
    return make_user("manager", "account_manager")


@pytest.fixture
def organization(db):
    return Client.objects.create(name="Example Office Services", account_number="EXOFF")


@pytest.fixture
def supplier(module_on, lead):
    return suppliers.create(
        actor=lead, name="Example Dispatch Partners", kind=Kind.SERVICE, service="Courier service"
    )


@pytest.fixture
def pdf():
    return inspect_bytes("terms.pdf", text_pdf(["Courier service terms"]))
