"""Reading and demonstration writers alongside grants that hold a group's stored name."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from queue import Queue

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import connection, transaction
from django.urls import reverse

from accounts.models import User
from accounts.setup import setup_lab
from audit_review.seed import UNUSED_USERNAME
from core.management.commands.seed_demo import DEMO_LAB_NAME
from documents import reading, services
from documents.models import ReadingRequest
from teams.services import add_member
from tests.test_review_controlled_documents import document_demo_commands as document_demo_commands

from .test_concurrency import in_thread
from .test_reading_requests import ack, assign
from .test_reading_roles import asked_events, assign_role, group_of
from .test_review_reading_roles_round1_transactions import browser, one_asked
from .test_review_reading_roles_round2_signals import effective as effective
from .test_review_reading_roles_round3_transactions import (
    assert_blocked_by_this_transaction,
    run_with_lock_observation,
)
from .test_reviews import approve, schedule, submit, upload

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("writer", ["named assignment", "team join", "effective date"])
def test_mixed_grant_and_reading_writer_agree_on_the_same_recipient(
    effective, lead, director, make_user, team, pdf, writer
):
    document, version = effective
    reader = make_user("evening-reader", "technical")
    role = group_of("account_manager")
    shift = Group.objects.create(name="Evening rotation")
    assign_role(lead, document, role.name)
    if writer == "team join":
        assign(lead, document, team=team)
        write = partial(add_member, actor=lead, team=team, user=reader)
    elif writer == "effective date":
        upcoming = upload(lead, document, pdf, label="2")
        submit(lead, document, upcoming)
        approve(director, document, upcoming)
        due = services.laboratory_today() + timedelta(days=3)
        write = partial(schedule, lead, document, upcoming, due)
    else:
        write = partial(assign, lead, document, person=reader)

    announced = Queue()
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            reader.groups.add(shift, role)
            future = pool.submit(
                in_thread(
                    partial(run_with_lock_observation, write, [reading.AUDIENCE_LOCK], announced)
                )
            )
            assert_blocked_by_this_transaction(future, announced)
        future.result(timeout=15)

    one_asked(reader, version)
    event = next(e for e in asked_events(document) if e.after["version"] == version.pk)
    assert event.after["roles"] == [role.name]
    assert set(reader.groups.values_list("name", flat=True)) == {"technical", role.name, shift.name}
    if writer == "effective date":
        one_asked(reader, upcoming)
        assert ReadingRequest.objects.get(version=upcoming, person=reader).asked_on == due


def test_reader_can_acknowledge_during_a_mixed_grant(effective, lead, make_user):
    document, version = effective
    reader = make_user("confirmed-reader", "technical")
    role = group_of("account_manager")
    shift = Group.objects.create(name="Saturday rotation")
    assign(lead, document, person=reader)
    assign_role(lead, document, role.name)

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            reader.groups.add(shift, role)
            signed = pool.submit(in_thread(partial(ack, reader, document, version))).result(
                timeout=15
            )
            assert signed.sign_off_id

    one_asked(reader, version)
    assert (
        ReadingRequest.objects.get(person=reader, version=version).sign_off_id == signed.sign_off_id
    )
    assert set(reader.groups.values_list("name", flat=True)) == {"technical", role.name, shift.name}


def test_seed_reads_the_role_after_a_group_editor_finishes(make_user, document_demo_commands):
    owner = make_user("demo-role-editor", is_superuser=True, is_staff=True)
    setup_lab(username=owner.username, lab_name=DEMO_LAB_NAME)
    role = Group.objects.get(name="admin")
    permission = Permission.objects.get(content_type__app_label="auth", codename="view_group")
    editor = browser(owner)
    page = reverse("admin:auth_group_change", args=[role.pk])
    announced = Queue()

    def seed():
        def observe(execute, sql, params, many, context):
            if "auth_group" in sql and "FOR SHARE" in sql and params == [[role.pk]]:
                announced.put(connection.connection.info.backend_pid)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            document_demo_commands("seed_demo")

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert editor.post(page, {"permissions": [permission.pk]}).status_code == 302
            seeding = pool.submit(in_thread(seed))
            assert_blocked_by_this_transaction(seeding, announced)
            assert not User.objects.filter(username="demo_admin").exists()
        seeding.result(timeout=60)

    assert role.permissions.filter(pk=permission.pk).exists()
    assert role.user_set.filter(username="demo_admin").exists()
    assert User.objects.get(username=UNUSED_USERNAME).groups.get().name == "technical"
