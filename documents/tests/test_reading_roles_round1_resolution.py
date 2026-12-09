"""Cases next to the review's findings on reading assignments to roles: every way of giving a role
takes the lock on who is asked before the membership is written, so two changes giving one
account one role never wait for each other; whether a group is a role is decided from its name
as stored, held until the change commits, and a group that is not a role takes no lock; and one
change giving a role to several people reads one laboratory day. Synthetic data only."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.db import connection, transaction
from django.test import Client

from accounts.admin import CHANGED_SINCE_DRAWN
from accounts.models import User
from accounts.setup import setup_lab
from accounts.tests.test_confirm_identity import account_change
from documents import reading, services
from documents.models import ReadingRequest

from .test_concurrency import fresh, in_thread, outcome
from .test_reading_requests import release
from .test_reading_roles import assign_role, group_of

MEMBERSHIPS = connection.ops.quote_name(User.groups.through._meta.db_table)
# pg_locks shows an advisory lock's 64-bit key as two 32-bit halves.
AUDIENCE_HIGH, AUDIENCE_LOW = reading.AUDIENCE_LOCK >> 32, reading.AUDIENCE_LOCK & 0xFFFFFFFF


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


def asked(person, version):
    return ReadingRequest.objects.filter(version=version, person=person).count()


# ------------------------------------------------------------------------------ lock order


def order_of(work):
    """The order in which `work` takes the lock on who is asked and writes a role membership."""
    steps = []

    def observe(execute, sql, params, many, context):
        if "pg_advisory_xact_lock(" in sql and list(params or ()) == [reading.AUDIENCE_LOCK]:
            step = "audience"
        elif sql.startswith(f"INSERT INTO {MEMBERSHIPS} "):
            step = "membership"
        else:
            step = None
        if step and step not in steps:
            steps.append(step)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(observe):
        work()
    return steps


GIVING = {
    "account.groups.add": lambda person, group: person.groups.add(group),
    "group.user_set.add": lambda person, group: group.user_set.add(person),
    "account.groups.set": lambda person, group: person.groups.set([*person.groups.all(), group]),
}


@pytest.mark.django_db
@pytest.mark.parametrize("path", list(GIVING))
def test_every_way_of_giving_a_role_holds_who_is_asked_before_the_membership(
    setup, lead, make_user, path
):
    document, v1, _ = setup
    assign_role(lead, document, "supervisor")
    person = make_user("given-a-role", "technical")
    steps = order_of(lambda: GIVING[path](person, Group.objects.get(name="supervisor")))
    assert steps == ["audience", "membership"]
    assert asked(person, v1) == 1


@pytest.mark.django_db
def test_setup_lab_giving_an_existing_account_a_role_holds_who_is_asked_first(
    setup, lead, make_user
):
    document, v1, _ = setup
    assign_role(lead, document, "supervisor")
    person = make_user("set-up-later", "technical")
    steps = order_of(
        lambda: setup_lab(
            lab_name="Example Laboratory", username=person.username, roles=["supervisor"]
        )
    )
    assert steps == ["audience", "membership"]
    assert asked(person, v1) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("path", list(GIVING))
def test_a_group_that_is_not_a_role_takes_no_lock_on_who_is_asked(setup, make_user, path):
    document, v1, _ = setup
    person = make_user("joins-a-shift", "technical")
    shift = Group.objects.create(name="Night shift")
    assert order_of(lambda: GIVING[path](person, shift)) == ["membership"]
    assert asked(person, v1) == 0


def waiting_for_locks():
    """How many connections to this database wait for a lock (a row, an advisory lock)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        return cursor.fetchone()[0]


def wait_for_waiters(count):
    deadline = time.monotonic() + 10
    while waiting_for_locks() < count:
        assert time.monotonic() < deadline, f"fewer than {count} waiting for a lock"
        time.sleep(0.05)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first", ["account page", "other change"])
@pytest.mark.parametrize("path", [*GIVING, "setup_lab"])
def test_the_account_page_and_another_change_giving_one_role_to_one_account_both_commit(
    setup, lead, make_user, path, first
):
    """A writer holds who is asked while the account page and another change each give the same
    person the same role and line up behind it, in either order. Were the other change to write
    the membership before taking the lock, the page, let through first, would wait for that
    membership while the other change waited for the lock the page holds: a deadlock."""
    document, v1, _ = setup
    assign_role(lead, document, "supervisor")
    person = make_user("granted-twice", "technical")
    owner = make_user("owner", "admin", is_staff=True, is_superuser=True)
    held, release_hold = threading.Event(), threading.Event()

    def writer():
        with transaction.atomic():
            reading.hold_audience()
            held.set()
            release_hold.wait(timeout=20)
        return "committed"

    def page():
        http = Client()
        http.force_login(owner)
        technical = Group.objects.get(name="technical")
        supervisor = Group.objects.get(name="supervisor")
        return account_change(http, person, groups=[technical.pk, supervisor.pk])

    def other():
        if path == "setup_lab":
            setup_lab(lab_name="Example Laboratory", username=person.username, roles=["supervisor"])
        else:
            GIVING[path](User.objects.get(pk=person.pk), Group.objects.get(name="supervisor"))
        return "committed"

    order = [page, other] if first == "account page" else [other, page]
    with ThreadPoolExecutor(3) as pool:
        holding = pool.submit(in_thread(writer))
        try:
            assert held.wait(timeout=10)
            futures = {}
            # Each lines up behind the writer (setup_lab, second, waits for the account's gate
            # the page took before the writer's lock), in this order.
            for count, work in enumerate(order, start=1):
                futures[work] = pool.submit(in_thread(work))
                wait_for_waiters(count)
        finally:
            release_hold.set()
        results = [outcome(holding), outcome(futures[page]), outcome(futures[other])]
    assert results[0] == "committed", results
    assert results[2] == "committed", results
    status = getattr(results[1], "status_code", None)
    if path == "setup_lab" and first == "other change" and status == 200:
        # setup_lab recorded its change of the account first: the page, drawn before it, is
        # refused as stale rather than saved over it.
        assert CHANGED_SINCE_DRAWN in results[1].context["adminform"].form.non_field_errors()
    else:
        assert status == 302, results
    assert set(User.objects.get(pk=person.pk).groups.values_list("name", flat=True)) == {
        "technical",
        "supervisor",
    }
    assert asked(person, v1) == 1


# ------------------------------------------------------------------------------ stored names


@pytest.mark.django_db
def test_a_role_group_loaded_before_it_was_renamed_away_asks_nobody(setup, lead, make_user):
    """The group was a role when the caller loaded it; renamed since, adding someone through that
    instance does not make them a holder, so nobody is asked."""
    document, v1, _ = setup
    stale = group_of("account_manager")
    assign_role(lead, document, "account_manager")
    Group.objects.filter(pk=stale.pk).update(name="Former account managers")
    person = make_user("joins-the-renamed-group", "technical")
    assert order_of(lambda: stale.user_set.add(person)) == ["membership"]
    assert person.pk not in reading.assigned_people(document)
    assert asked(person, v1) == 0


@pytest.mark.django_db
def test_an_account_given_a_group_loaded_before_it_took_a_role_name_is_asked(
    setup, lead, make_user
):
    """The account's side, given a group instance loaded under its old name: the stored name
    decides, as on the group's side."""
    document, v1, _ = setup
    Group.objects.filter(name="account_manager").delete()
    stale = Group.objects.create(name="Review shift")
    assign_role(lead, document, "account_manager")
    Group.objects.filter(pk=stale.pk).update(name="account_manager")
    person = make_user("given-the-renamed-group", "technical")
    person.groups.add(stale)
    assert person.pk in reading.assigned_people(document)
    assert asked(person, v1) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["account.groups.add", "group.user_set.add"])
def test_a_grant_waits_for_a_rename_under_way_and_reads_the_new_name(setup, lead, make_user, path):
    """A group is being renamed to a role's name, not yet committed, when someone is added to
    it: the grant waits for the rename (it holds the group's name), reads the role's name, holds
    who is asked before the membership and asks the person."""
    document, v1, _ = setup
    Group.objects.filter(name="account_manager").delete()
    shift = Group.objects.create(name="Review shift")
    assign_role(lead, document, "account_manager")
    person = make_user("joins-during-a-rename", "technical")
    renamed, release_rename = threading.Event(), threading.Event()

    def rename():
        with transaction.atomic():
            Group.objects.filter(pk=shift.pk).update(name="account_manager")
            renamed.set()
            release_rename.wait(timeout=20)
        return "committed"

    def grant():
        account, group = User.objects.get(pk=person.pk), Group.objects.get(pk=shift.pk)
        assert group.name == "Review shift"  # as loaded: the rename is not committed
        return order_of(lambda: GIVING[path](account, group))

    with ThreadPoolExecutor(2) as pool:
        renaming = pool.submit(in_thread(rename))
        try:
            assert renamed.wait(timeout=10)
            granting = pool.submit(in_thread(grant))
            wait_for_waiters(1)
        finally:
            release_rename.set()
        results = [outcome(renaming), outcome(granting)]
    assert results == ["committed", ["audience", "membership"]], results
    assert asked(person, v1) == 1


# ------------------------------------------------------------------------------ one day


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["group.user_set.add", "account.groups.add"])
def test_one_change_giving_a_role_reads_the_laboratory_day_once(
    setup, lead, make_user, monkeypatch, path
):
    """However many people and roles one change names, the day they are asked from is read once:
    a clock that moves on at every reading gives everyone the first reading's day."""
    document, v1, today = setup
    assign_role(lead, document, "supervisor")
    assign_role(lead, document, "account_manager")
    people = [make_user(f"bulk-{n}", "technical") for n in range(3)]
    readings = iter(today + timedelta(days=n) for n in range(100))
    monkeypatch.setattr(services, "laboratory_today", lambda: next(readings))
    supervisor, managers = Group.objects.get(name="supervisor"), group_of("account_manager")
    if path == "group.user_set.add":
        supervisor.user_set.add(*people)
    else:
        for person in people:
            person.groups.add(supervisor, managers)
    days = set(
        ReadingRequest.objects.filter(version=v1, person__in=people).values_list(
            "person_id", "asked_on"
        )
    )
    assert {person for person, _ in days} == {person.pk for person in people}
    if path == "group.user_set.add":
        assert {day for _, day in days} == {today}
    else:  # one change per person, each reading the day once
        assert sorted(day for _, day in days) == [today + timedelta(days=n) for n in range(3)]
