"""Custom group memberships and document reading on independent PostgreSQL connections."""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from queue import Queue

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.urls import reverse

from accounts.acting import ACCESS_GATE, INT4
from accounts.models import User
from accounts.setup import setup_lab
from accounts.tests.test_admin import add_user
from core.models import AuditEvent
from documents import reading, services
from documents.models import ReadingRequest
from teams.services import add_member

from .test_concurrency import fresh, in_thread
from .test_reading_requests import ack, assign
from .test_review_reading_roles_round1_transactions import browser, drawn_page, one_asked
from .test_reviews import approve, in_effect, new_document, schedule, submit, upload

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def owner(make_user):
    return make_user("custom-group-editor", is_superuser=True, is_staff=True)


@pytest.fixture
def shift():
    return Group.objects.create(name="Weekend rotation")


@pytest.fixture
def released(lead, director, team, pdf, module_on):
    document = new_document(lead, team)
    today = services.laboratory_today()
    return document, in_effect(lead, director, document, pdf, day=today)


def assert_blocked_by_this_transaction(future, announced):
    """Confirm PostgreSQL identified this connection as the worker's blocker."""
    worker_pid = announced.get(timeout=10)
    deadline = time.monotonic() + 10
    with connection.cursor() as cursor:
        while True:
            cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [worker_pid])
            if cursor.fetchone()[0]:
                return
            if future.done():
                future.result()
                pytest.fail("The worker finished before this transaction committed.")
            assert time.monotonic() < deadline, "PostgreSQL did not report the expected wait."
            time.sleep(0.02)


def run_with_lock_observation(work, parameters, announced):
    """Announce the worker's PostgreSQL connection when it asks for the expected lock."""

    def observe(execute, sql, params, many, context):
        if "pg_advisory_xact_lock" in sql and list(params or ()) == parameters:
            announced.put(connection.connection.info.backend_pid)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(observe):
        return work()


@pytest.fixture(params=["assign", "effective date", "team member"])
def reading_work(request, released, lead, director, team, pdf, make_user):
    document, version = released
    reader = make_user("procedure-reader", "technical")
    if request.param == "assign":
        work = partial(assign, lead, document, person=reader)
    elif request.param == "effective date":
        assign(lead, document, person=reader)
        version = upload(lead, document, pdf, label="2")
        submit(lead, document, version)
        approve(director, document, version)
        work = partial(
            schedule, lead, document, version, services.laboratory_today() + timedelta(days=1)
        )
    else:
        assign(lead, document, team=team)
        work = partial(add_member, actor=lead, team=team, user=reader)
    return work, version, reader


@pytest.fixture(params=["account add", "account change", "forward", "reverse", "set"])
def add_custom_group(request, shift, make_user, owner):
    username = "rotation-member"
    if request.param == "account add":
        work = partial(
            add_user,
            browser(owner),
            username=username,
            email=f"{username}@example.invalid",
            groups=[shift.pk],
        )
    else:
        person = make_user(username, "client_services")
        keep = list(person.groups.values_list("pk", flat=True))
        if request.param == "account change":
            work = drawn_page(owner, person, groups=[*keep, shift.pk])
        elif request.param == "forward":
            work = partial(person.groups.add, shift)
        elif request.param == "reverse":
            work = partial(shift.user_set.add, person)
        else:
            work = partial(person.groups.set, [*keep, shift.pk])
    return work, username


def test_custom_membership_waits_for_reading_writer_then_both_commit(
    reading_work, add_custom_group, shift
):
    """The unrelated person joins a custom group only after the reading writer commits."""
    write_reading, version, reader = reading_work
    join_group, username = add_custom_group
    announced = Queue()
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            write_reading()
            saving = pool.submit(
                in_thread(
                    partial(
                        run_with_lock_observation, join_group, [reading.AUDIENCE_LOCK], announced
                    )
                )
            )
            assert_blocked_by_this_transaction(saving, announced)
            assert not shift.user_set.filter(username=username).exists()
        saved = saving.result(timeout=15)
    if saved is not None:
        assert saved.status_code == 302
    member = User.objects.get(username=username)
    assert shift.user_set.filter(pk=member.pk).exists()
    assert not ReadingRequest.objects.filter(person=member).exists()
    one_asked(reader, version)


@pytest.mark.parametrize("group_path", ["own membership", "another account page"])
def test_acknowledgement_commits_while_a_custom_group_grant_is_still_open(
    group_path, released, shift, lead, owner, make_user
):
    """Acknowledging an existing request takes no reading audience lock."""
    document, version = released
    reader = make_user("acknowledging-reader", "technical")
    assign(lead, document, person=reader)
    if group_path == "own membership":
        member = reader
        save = partial(member.groups.add, shift)
    else:
        member = make_user("another-reader", "client_services")
        save = drawn_page(
            owner, member, groups=[*member.groups.values_list("pk", flat=True), shift.pk]
        )
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            saved = save()
            if saved is not None:
                assert saved.status_code == 302
            signed = pool.submit(in_thread(partial(ack, reader, document, version))).result(
                timeout=15
            )
            assert signed.sign_off_id
    assert shift.user_set.filter(pk=member.pk).exists()
    assert (
        ReadingRequest.objects.get(version=version, person=reader).sign_off_id == signed.sign_off_id
    )
    assert AuditEvent.objects.filter(action="document.reading_acknowledged").count() == 1


def test_own_account_page_and_acknowledgement_still_use_the_account_gate(
    released, shift, lead, owner, make_user
):
    document, version = released
    reader = make_user("signer-being-edited", "technical")
    assign(lead, document, person=reader)
    save = drawn_page(owner, reader, groups=[*reader.groups.values_list("pk", flat=True), shift.pk])
    announced = Queue()
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert save().status_code == 302
            signing = pool.submit(
                in_thread(
                    partial(
                        run_with_lock_observation,
                        partial(ack, reader, document, version),
                        [ACCESS_GATE, reader.pk % INT4],
                        announced,
                    )
                )
            )
            assert_blocked_by_this_transaction(signing, announced)
            assert ReadingRequest.objects.get(version=version, person=reader).sign_off_id is None
        signed = signing.result(timeout=15)
    assert signed.sign_off_id
    assert shift.user_set.filter(pk=reader.pk).exists()
    assert (
        ReadingRequest.objects.get(person=reader, version=version).sign_off_id == signed.sign_off_id
    )


def test_group_page_edits_permissions_while_reading_assignment_is_open(
    owner, released, lead, shift, make_user
):
    document, version = released
    reader = make_user("group-page-reader", "technical")
    http = browser(owner)
    url = reverse("admin:auth_group_change", args=[shift.pk])
    page = http.get(url)
    fields = page.context["adminform"].form.fields
    assert "permissions" in fields
    assert not {"users", "user_set", "members"}.intersection(fields)
    permission = Permission.objects.get(codename="approve_procedures")
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assign(lead, document, person=reader)
            saved = pool.submit(
                in_thread(
                    partial(http.post, url, {"name": shift.name, "permissions": [permission.pk]})
                )
            ).result(timeout=15)
            assert saved.status_code == 302
    assert shift.permissions.filter(pk=permission.pk).exists()
    assert not shift.user_set.exists()
    one_asked(reader, version)


def test_setup_adds_only_laboratory_roles(shift, make_user):
    person = make_user("setup-custom-group", "technical")
    with pytest.raises(ValidationError, match="Unknown role"):
        setup_lab(username=person.username, roles=[shift.name])
    assert list(fresh(person).groups.values_list("name", flat=True)) == ["technical"]
    assert not ReadingRequest.objects.filter(person=person).exists()


def test_reading_writer_waits_for_uncommitted_custom_group_membership(
    reading_work, shift, make_user
):
    """The custom group's transaction holds the audience until its membership commits."""
    write_reading, version, reader = reading_work
    member = make_user("separate-shift-member", "client_services")
    announced = Queue()
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            shift.user_set.add(member)
            writing = pool.submit(
                in_thread(
                    partial(
                        run_with_lock_observation, write_reading, [reading.AUDIENCE_LOCK], announced
                    )
                )
            )
            assert_blocked_by_this_transaction(writing, announced)
            assert not ReadingRequest.objects.filter(version=version, person=reader).exists()
        writing.result(timeout=15)
    assert shift.user_set.filter(pk=member.pk).exists()
    assert not ReadingRequest.objects.filter(person=member).exists()
    one_asked(reader, version)
