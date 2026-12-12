"""Reading assignments to roles under concurrent changes: a role given while a document is assigned
to it, or while a version of a document assigned to it is given its effective date, asks the person
either way; and the account page giving a role while another writer asks that person commits both,
without a deadlock. Synthetic data only."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth.models import Group
from django.db import transaction
from django.test import Client

from accounts.models import User
from accounts.tests.test_confirm_identity import account_change
from documents import reading, services
from documents.models import ReadingRequest
from teams.models import Team, TeamMembership

from .test_concurrency import fresh, in_thread, outcome
from .test_reading_concurrency import paused_audience
from .test_reading_requests import assign, release


@pytest.fixture
def setup(module_on, lead, director, team, pdf):
    document = services.create_document(
        actor=lead,
        number="SOP-CHEM-012",
        title="Glucose assay",
        doc_type="procedure",
        owner_team=team,
    )
    today = services.laboratory_today()
    v1 = release(lead, director, document, pdf, "1", today - timedelta(days=10))
    return fresh(document), v1, today


def assign_role(actor, document, role):
    current = fresh(document)
    return reading.assign(
        actor=actor,
        document=current,
        expected_revision=current.revision,
        role=role,
        reason="The assignee uses this document in their work.",
    )


def give_role(person, role):
    User.objects.get(pk=person.pk).groups.add(Group.objects.get(name=role))


@pytest.mark.django_db(transaction=True)
def test_a_role_given_while_the_role_is_assigned_is_asked(setup, lead, make_user):
    document, v1, _ = setup
    person = make_user("newly-supervising", "technical")
    with paused_audience(2):
        with ThreadPoolExecutor(2) as pool:
            given = pool.submit(in_thread(lambda: give_role(person, "supervisor")))
            assigned = pool.submit(in_thread(lambda: assign_role(lead, document, "supervisor")))
            results = [outcome(given), outcome(assigned)]
    assert not any(isinstance(result, Exception) for result in results), results
    assert ReadingRequest.objects.filter(version=v1, person=person).exists()


@pytest.mark.django_db(transaction=True)
def test_a_role_given_while_a_version_is_given_its_date_is_asked_to_read_it(
    setup, lead, director, pdf, make_user
):
    document, v1, today = setup
    assign_role(lead, document, "supervisor")
    person = make_user("newly-supervising", "technical")
    with mock.patch.object(services, "schedule_version", lambda **kwargs: None):
        v2 = release(lead, director, document, pdf, "2", today)
    assert v2.effective_from is None

    def schedule():
        current = fresh(document)
        return services.schedule_version(
            actor=lead,
            document=current,
            version_id=v2.pk,
            effective_from=today + timedelta(days=3),
            expected_revision=current.revision,
            reason="Release the approved document for use.",
        )

    with paused_audience(2):
        with ThreadPoolExecutor(2) as pool:
            given = pool.submit(in_thread(lambda: give_role(person, "supervisor")))
            scheduled = pool.submit(in_thread(schedule))
            results = [outcome(given), outcome(scheduled)]
    assert not any(isinstance(result, Exception) for result in results), results
    assert ReadingRequest.objects.get(version=v2, person=person).asked_on == today + timedelta(
        days=3
    )
    assert ReadingRequest.objects.filter(version=v1, person=person).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("target", ["team", "role", "person"])
def test_the_account_page_giving_a_role_waits_for_a_writer_asking_that_person(
    setup, lead, make_user, target
):
    """A writer holds who is asked and has asked the person (its request's reference to the
    account is checked when it commits); the account's page, saving a new role for that person
    meanwhile, waits for that writer before it updates the account's row, so both commit (were the
    row updated first, the writer's check at COMMIT and the page's wait would deadlock)."""
    document, v1, _ = setup
    person = make_user("asked-person", "technical")
    if target == "team":
        squad = Team.objects.create(slug="race-squad", name="Race squad")
        TeamMembership.objects.create(team=squad, user=person)
        kwargs = {"team": squad}
    elif target == "role":
        kwargs = {"role": "technical"}
    else:
        kwargs = {"person": person}
    owner = make_user("owner", "admin", is_staff=True, is_superuser=True)
    writer_holds = threading.Event()
    page_started = threading.Event()

    def writer():
        with transaction.atomic():
            current = fresh(document)
            if "role" in kwargs:
                reading.assign(
                    actor=lead,
                    document=current,
                    expected_revision=current.revision,
                    reason="The assigned role uses this procedure.",
                    **kwargs,
                )
            else:
                assign(lead, document, **kwargs)
            assert ReadingRequest.objects.filter(version=v1, person=person).exists()
            writer_holds.set()
            page_started.wait(timeout=10)
            time.sleep(1.5)  # the page reaches its wait (PostgreSQL detects deadlocks after 1 s)
        return "committed"

    def page():
        writer_holds.wait(timeout=10)
        http = Client()
        http.force_login(owner)
        supervisor = Group.objects.get(name="supervisor")
        technical = Group.objects.get(name="technical")
        page_started.set()
        return account_change(http, person, groups=[technical.pk, supervisor.pk])

    with ThreadPoolExecutor(2) as pool:
        written = pool.submit(in_thread(writer))
        saved = pool.submit(in_thread(page))
        results = [outcome(written), outcome(saved)]
    assert results[0] == "committed", results
    assert getattr(results[1], "status_code", None) == 302, results
    assert set(User.objects.get(pk=person.pk).groups.values_list("name", flat=True)) == {
        "technical",
        "supervisor",
    }
    assert ReadingRequest.objects.filter(version=v1, person=person).count() == 1
