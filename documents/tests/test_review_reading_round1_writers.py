"""Reading requests decided by concurrent team and document changes, using synthetic records."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction

from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from teams.services import add_member, update_team

from .test_concurrency import in_thread
from .test_flow import approved, fresh, new_document
from .test_reading_requests import assign, events, release
from .test_review_reviews_round1_concurrent import backend_pid

pytestmark = pytest.mark.django_db(transaction=True)

JOIN_LIMIT = (
    "Documented limit (round 2 resolution): adding a team member reads each assigned document in "
    "turn without holding it (documents.reading.ask_team_member; docs/architecture.md, "
    "docs/product.md Known limits); holding them deadlocked with document edits (round 2 "
    "finding 1)."
)


def wait_for_any_blocker(blocked_pid, owner_pids):
    deadline = monotonic() + 10
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute("SELECT pg_blocking_pids(%s)", [blocked_pid])
            if owner_pids.intersection(cursor.fetchone()[0]):
                return
            sleep(0.01)
    pytest.fail("The member did not wait for either save")


@pytest.mark.parametrize("first_save", ["assign", "schedule"])
def test_member_assignment_and_effective_date_saved_together(
    module_on, lead, director, team, tech, agent, pdf, first_save
):
    today = services.laboratory_today()
    later = today + timedelta(days=3)
    document = new_document(lead, team)
    v1 = release(lead, director, document, pdf, "1", today - timedelta(days=1))
    v2 = approved(lead, director, document, pdf, "2")
    add_member(actor=lead, team=team, user=agent)
    document = fresh(document)
    choose = partial(
        reading.assign,
        actor=lead,
        document=document,
        team=team,
        reason="The team uses this document.",
    )
    schedule = partial(
        services.schedule_version,
        actor=lead,
        document=document,
        version_id=v2.pk,
        effective_from=later,
        reason="Set the date of the new version.",
    )
    first, second = (choose, schedule) if first_save == "assign" else (schedule, choose)

    # Both forms carry the same revision. Hold the winning transaction open until the other
    # document save and the membership change really are waiting on PostgreSQL locks.
    def second_save():
        other_pid.put(backend_pid())
        return second(expected_revision=document.revision)

    def join():
        member_pid.put(backend_pid())
        return add_member(actor=lead, team=team, user=tech)

    other_pid, member_pid = Queue(), Queue()
    with ThreadPoolExecutor(max_workers=2) as pool:
        with transaction.atomic():
            first(expected_revision=document.revision)
            pending_save = pool.submit(in_thread(second_save))
            joining = pool.submit(in_thread(join))
            # Adapted (round 1 resolution): an assignment holds the team before the document, so
            # the second save and the member being added may wait for each other's hold on the
            # team, whichever came first, and that one for the first transaction, instead of each
            # waiting for the first directly.
            first_pid = backend_pid()
            save_pid, joiner_pid = other_pid.get(timeout=10), member_pid.get(timeout=10)
            wait_for_any_blocker(save_pid, {first_pid, joiner_pid})
            wait_for_any_blocker(joiner_pid, {first_pid, save_pid})
        joining.result(timeout=15)
        with pytest.raises(ValidationError) as refusal:
            pending_save.result(timeout=15)
    assert refusal.value.messages == [services.STALE]
    second(expected_revision=fresh(document).revision)

    expected = {
        (person.pk, version.pk, day)
        for person in (agent, tech)
        for version, day in ((v1, today), (v2, later))
    }
    requests = ReadingRequest.objects.values_list("person_id", "version_id", "asked_on")
    assert set(requests) == expected
    recorded = Counter(
        (who, event.after["version"], event.after["asked_on"])
        for event in events(document, "document.reading_asked")
        for who in event.after["people"]
    )
    assert recorded == Counter((who, version, day.isoformat()) for who, version, day in expected)


def wait_for_finish_or_block(future, target_pid, owner_pid):
    """Let a concurrent service finish, or return when it must wait for the paused writer."""
    deadline = monotonic() + 10
    with connection.cursor() as cursor:
        while not future.done():
            cursor.execute("SELECT pg_blocking_pids(%s)", [target_pid])
            if owner_pid in cursor.fetchone()[0]:
                return
            assert monotonic() < deadline
            sleep(0.01)


@pytest.mark.xfail(strict=True, reason=JOIN_LIMIT)
def test_one_team_join_uses_one_retirement_state_for_its_documents(
    module_on, lead, director, team, tech, pdf, monkeypatch
):
    # Retire A then B on separate normal service calls. The team join can precede both
    # retirements, follow both, or fall in between (only B). A alone was never available.
    today = services.laboratory_today()
    documents = [new_document(lead, team, "SOP-A"), new_document(lead, team, "SOP-B")]
    for document in documents:
        release(lead, director, document, pdf, "1", today - timedelta(days=1))
        assign(lead, document, team=team)

    partition = Queue()
    retire_pid = Queue()
    resume = Event()
    ask = reading._ask_assigned

    def ask_one(actor, document, people, because, day):
        result = ask(actor, document, people, because, day)
        if document.pk == documents[0].pk:
            partition.put(backend_pid())
            assert resume.wait(timeout=20)
        return result

    monkeypatch.setattr(reading, "_ask_assigned", ask_one)

    def retire():
        retire_pid.put(backend_pid())
        for document in documents:
            services.retire_document(
                actor=lead,
                document=document,
                expected_revision=fresh(document).revision,
                retired_on=today,
                reason="Withdraw this issue.",
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            joining = pool.submit(in_thread(partial(add_member, actor=lead, team=team, user=tech)))
            member_pid = partition.get(timeout=10)
            retiring = pool.submit(in_thread(retire))
            target_pid = retire_pid.get(timeout=10)
            # If retirement and joining serialize on a lock, let the join finish first.
            wait_for_finish_or_block(retiring, target_pid, member_pid)
        finally:
            resume.set()
        joining.result(timeout=15)
        retiring.result(timeout=15)

    asked = set(
        ReadingRequest.objects.filter(person=tech).values_list(
            "version__document__number", flat=True
        )
    )
    assert asked in ({"SOP-A", "SOP-B"}, {"SOP-B"}, set()), f"Join recorded {sorted(asked)}"


@pytest.mark.parametrize("change", ["account-deactivated", "role-removed", "team-deactivated"])
def test_assignment_target_still_qualifies_when_the_assignment_is_recorded(
    module_on, lead, director, admin, team, tech, pdf, monkeypatch, change
):
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    for_team = change == "team-deactivated"
    if for_team:
        add_member(actor=lead, team=team, user=tech)
    target = {"team": team} if for_team else {"person": tech}

    # Adapted (round 1 resolution): the target is now held (_held_team, _held_reader) before the
    # document and decided under that hold; the pause comes after the hold.
    eligibility_function = "_held_team" if for_team else "_held_reader"
    eligible = getattr(reading, eligibility_function)
    decision_pid, change_pid = Queue(), Queue()
    resume = Event()

    def pause_after_target_read(target):
        result = eligible(target)
        decision_pid.put(backend_pid())
        assert resume.wait(timeout=20)
        return result

    monkeypatch.setattr(reading, eligibility_function, pause_after_target_read)

    def end_eligibility():
        change_pid.put(backend_pid())
        if for_team:
            update_team(
                actor=admin,
                team_id=team.pk,
                expected_revision=team.revision,
                reason="Team closed.",
                is_active=False,
            )
        elif change == "role-removed":
            tech.groups.clear()
        else:
            user = fresh(tech)
            user.is_active = False
            user.save(update_fields=["is_active"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            assigning = pool.submit(in_thread(partial(assign, lead, document, **target)))
            writer_pid = decision_pid.get(timeout=10)
            changing = pool.submit(in_thread(end_eligibility))
            wait_for_finish_or_block(changing, change_pid.get(timeout=10), writer_pid)
            changed_first = changing.done()
            if changed_first:
                changing.result()
                # A third connection now sees the target ineligible with no assignment.
                if for_team:
                    assert not fresh(team).is_active
                elif change == "role-removed":
                    assert not fresh(tech).groups.exists()
                else:
                    assert not fresh(tech).is_active
                assert not ReadingAssignment.objects.filter(document=document, **target).exists()
        finally:
            resume.set()
        try:
            assigning.result(timeout=15)
        except ValidationError:
            saved = False
        else:
            saved = True
        changing.result(timeout=15)

    assert saved != changed_first, f"Assignment saved after {change} was visible"
    assert ReadingAssignment.objects.filter(document=document, **target).exists() == saved
    assert ReadingRequest.objects.filter(version=version, person=tech).exists() == saved
