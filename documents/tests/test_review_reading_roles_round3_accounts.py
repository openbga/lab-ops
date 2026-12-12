"""Group additions on the account page and attribution between the two account writers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from queue import Queue

import pytest
from django.contrib.auth.models import Group
from django.db import connection, transaction

from accounts.admin import CHANGED_SINCE_DRAWN
from accounts.models import User
from accounts.setup import setup_lab
from core.models import AuditEvent
from documents import reading, services
from documents.models import ReadingRequest

from .test_concurrency import in_thread
from .test_reading_roles import asked_events, assign_role, group_of
from .test_reading_roles_round1_resolution import MEMBERSHIPS
from .test_review_reading_roles_round1_transactions import drawn_page, one_asked, together
from .test_review_reading_roles_round2_signals import effective as effective
from .test_review_reading_roles_round2_signals import holds_audience
from .test_review_reviews_round1_concurrent import backend_pid, wait_for_blocker
from .test_reviews import approve, schedule, submit, upload

pytestmark = pytest.mark.django_db(transaction=True)


# Adapted after round 5: taking the lock on who is asked for every group deadlocked the account
# page with a change that renames one of its groups and adds a membership
# (desk/tests/test_review_decisions_read_before_a_wait_confirm.py), so only a laboratory role
# takes it and a custom group stays outside the lock.
@pytest.mark.parametrize(
    "keep_old,add_new",
    [(True, False), (False, False), (False, True), (True, True)],
    ids=["keep", "remove", "replace", "add"],
)
def test_account_update_holds_no_audience_for_custom_groups(make_user, keep_old, add_new):
    owner = make_user("rotation-editor", is_staff=True, is_superuser=True)
    person = make_user("rotation-worker", "technical")
    old = Group.objects.create(name="Early shift")
    new = Group.objects.create(name="Late shift")
    person.groups.add(old)
    groups = [group_of("technical").pk]
    if keep_old:
        groups.append(old.pk)
    if add_new:
        groups.append(new.pk)
    save = drawn_page(owner, person, first_name="Morgan", groups=groups)
    account_table = connection.ops.quote_name(User._meta.db_table)
    writes = []

    def observe(execute, sql, params, many, context):
        if sql.startswith(f"UPDATE {account_table} SET "):
            writes.append(("account", holds_audience()))
        elif sql.startswith(f"INSERT INTO {MEMBERSHIPS} "):
            writes.append(("membership", holds_audience()))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(observe):
        response = save()
    assert response.status_code == 302
    assert writes == [("account", False)] + ([("membership", False)] if add_new else [])
    person.refresh_from_db()
    assert person.first_name == "Morgan"
    assert set(person.groups.values_list("pk", flat=True)) == set(groups)


def test_custom_group_edit_and_scheduling_for_the_same_reader_commit(
    effective, lead, director, make_user, pdf
):
    document, current = effective
    owner = make_user("shift-editor", is_staff=True, is_superuser=True)
    person = make_user("evening-reader", "client_services")
    assign_role(lead, document, "client_services")
    upcoming = upload(lead, document, pdf, label="2")
    submit(lead, document, upcoming)
    approve(director, document, upcoming)
    due = services.laboratory_today() + timedelta(days=3)
    shift = Group.objects.create(name="Evening shift")
    page = drawn_page(owner, person, groups=[group_of("client_services").pk, shift.pk])

    saved, _ = together(page, partial(schedule, lead, document, upcoming, due))
    assert saved.status_code == 302
    assert shift.user_set.filter(pk=person.pk).exists()
    one_asked(person, current)
    one_asked(person, upcoming)
    assert ReadingRequest.objects.get(person=person, version=upcoming).asked_on == due


@pytest.mark.parametrize("first", ["account page", "setup"])
def test_only_the_first_account_writer_records_the_role_grant(effective, lead, make_user, first):
    document, version = effective
    owner = make_user("access-editor", is_staff=True, is_superuser=True)
    target = make_user("procedure-coordinator", "technical")
    setup_lab(username=lead.username, lab_name="Confirmation laboratory", update_lab=True)
    role = group_of("account_manager")
    assign_role(lead, document, role.name)
    page = drawn_page(owner, target, groups=[group_of("technical").pk, role.pk])
    setup = partial(setup_lab, username=target.username, roles=[role.name])
    earlier, later = (page, setup) if first == "account page" else (setup, page)
    waiter_pid = Queue()

    def second_writer():
        waiter_pid.put(backend_pid())
        return later()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            earlier_result = earlier()
            pending = pool.submit(in_thread(second_writer))
            wait_for_blocker(waiter_pid.get(timeout=10), backend_pid())
        later_result = pending.result(timeout=15)

    if first == "account page":
        assert earlier_result.status_code == 302
        assert not later_result.changed
        actor, action, reason = owner, "account.updated", reading.READING_DELIVERY_REASON
    else:
        assert earlier_result.changed
        assert later_result.status_code == 200
        assert CHANGED_SINCE_DRAWN in later_result.context["adminform"].form.non_field_errors()
        actor, action = target, "setup.account_roles_added"
        reason = reading.ROLE_GIVEN_WITHOUT_ACTOR

    (change,) = AuditEvent.objects.filter(
        object_type=User._meta.label_lower,
        object_id=str(target.pk),
        action__in=["account.updated", "setup.account_roles_added"],
    )
    assert (change.actor_id, change.action) == (actor.pk, action)
    assert change.before["groups"] == ["technical"]
    assert change.after["groups"] == sorted([role.name, "technical"])
    assert set(target.groups.values_list("name", flat=True)) == {role.name, "technical"}
    assert ReadingRequest.objects.filter(person=target, version=version).count() == 1
    (asked,) = asked_events(document)
    assert (asked.actor_id, asked.reason, asked.after["people"]) == (actor.pk, reason, [target.pk])
