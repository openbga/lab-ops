"""Synthetic staff, controlled documents and training fixtures."""

import pytest

from core.models import LabModule
from documents import services
from documents.tests import conftest as fixtures
from documents.tests.test_reading_requests import ack, assign
from documents.tests.test_reviews import in_effect, new_document
from training.models import TrainingType

admin = fixtures.admin
director = fixtures.director
lead = fixtures.lead
make_user = fixtures.make_user
pdf = fixtures.pdf
portal = fixtures.portal
quick_password_hasher = fixtures.quick_password_hasher
team = fixtures.team
tech = fixtures.tech


@pytest.fixture
def module_on(db):
    return LabModule.objects.create(key="training", is_enabled=True, revision=1)


@pytest.fixture
def basic(tech):
    return {
        "kind": TrainingType.GENERAL,
        "topic": "Client services orientation",
        "completed_on": services.laboratory_today(),
        "method": "Workshop",
        "trainer": "Robin Example",
        "attendees": [tech],
    }


@pytest.fixture
def version(lead, tech, director, team, pdf):
    LabModule.objects.create(key="documents", is_enabled=True, revision=1)
    document = new_document(lead, team, number="DOC-101")
    version = in_effect(lead, director, document, pdf, day=services.laboratory_today())
    assign(lead, document, person=tech)
    ack(tech, document, version)
    return version
