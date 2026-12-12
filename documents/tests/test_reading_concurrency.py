"""Reading under concurrent changes: two people acknowledge one version at the same moment, and
writers of who is asked (an assignment, a member added to a team, an effective date) running at the
same moment each see the others, so nobody assigned ends up not asked. Synthetic data only."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from documents import reading, services
from documents.models import ReadingRequest
from teams.models import Team
from teams.services import add_member

from .test_concurrency import fresh, in_thread, outcome
from .test_reading_requests import ack, assign, release


@pytest.fixture
def setup(module_on, lead, director, team, pdf, make_user):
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


def paused_audience(parties):
    """hold_audience made to wait until `parties` writers have written their own rows, so each
    reaches the lock with the other's rows not yet committed (the race the lock closes)."""
    barrier = threading.Barrier(parties)
    real = reading.hold_audience

    def held():
        try:
            barrier.wait(timeout=3)
        except threading.BrokenBarrierError:
            pass  # one writer waits on a row lock of the other: nothing to line up
        real()

    return mock.patch.object(reading, "hold_audience", held)


@pytest.mark.django_db(transaction=True)
def test_two_people_acknowledge_one_version_at_the_same_moment(setup, lead, team, make_user):
    document, v1, _ = setup
    first = make_user("reader1", "technical")
    second = make_user("reader2", "technical")
    assign(lead, document, person=first)
    assign(lead, document, person=second)
    barrier = threading.Barrier(2)

    def acknowledging(person):
        def work():
            barrier.wait(timeout=10)
            return ack(person, document, v1)

        return in_thread(work)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(acknowledging(person)) for person in (first, second)]
        results = [outcome(future) for future in futures]
    assert all(isinstance(result, ReadingRequest) for result in results), results
    assert ReadingRequest.objects.filter(version=v1, sign_off__isnull=False).count() == 2


@pytest.mark.django_db(transaction=True)
def test_a_member_added_while_their_team_is_assigned_is_asked(setup, lead, make_user):
    document, v1, _ = setup
    other_team = Team.objects.create(slug="reading-race", name="Reading race")
    joiner = make_user("joiner", "technical")
    with paused_audience(2):
        with ThreadPoolExecutor(2) as pool:
            joined = pool.submit(
                in_thread(lambda: add_member(actor=lead, team=other_team, user=joiner))
            )
            assigned = pool.submit(in_thread(lambda: assign(lead, document, team=other_team)))
            results = [outcome(joined), outcome(assigned)]
    assert not any(isinstance(result, Exception) for result in results), results
    assert ReadingRequest.objects.filter(version=v1, person=joiner).exists()


@pytest.mark.django_db(transaction=True)
def test_a_member_added_while_a_version_is_given_its_date_is_asked_to_read_it(
    setup, lead, director, pdf, make_user
):
    document, v1, today = setup
    other_team = Team.objects.create(slug="reading-race", name="Reading race")
    assign(lead, document, team=other_team)
    joiner = make_user("joiner", "technical")
    # Version 2 approved, waiting for its effective date.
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
            joined = pool.submit(
                in_thread(lambda: add_member(actor=lead, team=other_team, user=joiner))
            )
            scheduled = pool.submit(in_thread(schedule))
            results = [outcome(joined), outcome(scheduled)]
    assert not any(isinstance(result, Exception) for result in results), results
    asked = ReadingRequest.objects.get(version=v2, person=joiner)
    assert asked.asked_on == today + timedelta(days=3)
    assert ReadingRequest.objects.filter(version=v1, person=joiner).exists()


@pytest.mark.django_db(transaction=True)
def test_an_acknowledgement_and_the_next_version_taking_effect_today_make_one_outcome(
    setup, lead, director, pdf, make_user
):
    """Either the acknowledgement commits first, while its version is in effect, or it waits for
    the next version and is refused as lapsed: never an acknowledgement of a retired version."""
    document, v1, today = setup
    person = make_user("reader1", "technical")
    assign(lead, document, person=person)
    with mock.patch.object(services, "schedule_version", lambda **kwargs: None):
        v2 = release(lead, director, document, pdf, "2", today)
    barrier = threading.Barrier(2)

    def schedule():
        barrier.wait(timeout=10)
        current = fresh(document)
        return services.schedule_version(
            actor=lead,
            document=current,
            version_id=v2.pk,
            effective_from=today,
            expected_revision=current.revision,
            reason="Release the approved document for use.",
        )

    def acknowledging():
        barrier.wait(timeout=10)
        return ack(person, document, v1)

    with ThreadPoolExecutor(2) as pool:
        scheduled = pool.submit(in_thread(schedule))
        acknowledged = pool.submit(in_thread(acknowledging))
        results = [outcome(scheduled), outcome(acknowledged)]
    assert not isinstance(results[0], Exception), results
    request = ReadingRequest.objects.get(version=v1, person=person)
    if request.sign_off_id is None:
        assert reading.LAPSED in str(results[1])
    else:
        assert request.acknowledged_at < fresh(v2).scheduled_at


@pytest.mark.django_db(transaction=True)
def test_a_role_lost_while_acknowledging_refuses_or_signs_with_the_role(setup, lead, make_user):
    document, v1, _ = setup
    person = make_user("reader1", "technical")
    assign(lead, document, person=person)
    group = Group.objects.get(name="technical")
    barrier = threading.Barrier(2)

    def remove_role():
        barrier.wait(timeout=10)
        User.objects.get(pk=person.pk).groups.remove(group)

    def acknowledging():
        barrier.wait(timeout=10)
        return ack(person, document, v1)

    with ThreadPoolExecutor(2) as pool:
        removed = pool.submit(in_thread(remove_role))
        acknowledged = pool.submit(in_thread(acknowledging))
        results = [outcome(removed), outcome(acknowledged)]
    request = ReadingRequest.objects.select_related("sign_off").get(version=v1, person=person)
    if request.sign_off_id is not None:
        assert "Technical staff" in request.sign_off.signer_roles, results
