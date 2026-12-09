"""A real role group form and a membership change observe the group's names in commit order."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue

import pytest
from django.contrib.auth.models import Group
from django.db import connection, transaction
from django.urls import reverse

from core.models import AuditEvent
from documents import reading
from documents.models import ReadingRequest

from .test_concurrency import in_thread
from .test_reading_roles import (
    asked_events,
    assign_role,
    group_of,
    http_for,
    page_data,
)
from .test_reading_roles_round1_resolution import MEMBERSHIPS
from .test_review_reading_roles_round2_signals import holds_audience
from .test_review_reading_roles_round3_transactions import assert_blocked_by_this_transaction
from .test_review_reviews_round1_concurrent import backend_pid
from .test_reviews import in_effect, new_document

pytestmark = pytest.mark.django_db(transaction=True)


def submit_until_waiting(pool, operation):
    """Run the other writer and observe that PostgreSQL makes it wait for this transaction."""
    announced = Queue()

    def run():
        with transaction.atomic():
            announced.put(backend_pid())
            return operation()

    pending = pool.submit(in_thread(run))
    assert_blocked_by_this_transaction(pending, announced)
    return pending


@pytest.mark.parametrize("side", ["account-add", "account-set", "group-add"])
@pytest.mark.parametrize("name_after", ["account_manager", "Evening review"])
@pytest.mark.parametrize("order", ["renamed before grant", "rename under way", "grant under way"])
def test_group_editor_and_grant_use_the_name_in_force_at_the_membership_write(
    module_on, lead, director, make_user, team, pdf, side, name_after, order
):
    editor = make_user("group-editor", is_staff=True, is_superuser=True)
    person = make_user("new-reader", "technical")
    recipients = [person]
    if side == "group-add":
        recipients.append(make_user("second-reader", "technical"))
    reader_ids = sorted(user.pk for user in recipients)
    document = new_document(lead, team)
    version = in_effect(lead, director, document, pdf)
    role_name = "account_manager"
    # On a database run with the role groups pre-created, make this role's name available.
    Group.objects.filter(name=role_name).delete()
    assign_role(lead, document, role_name)
    initial_name = "Morning review"
    group = Group.objects.create(name=initial_name)
    extra_custom = Group.objects.create(name="Weekend cover")
    extra_role = group_of("client_services")
    # Keep the instance loaded before opening the page. Only the stored name decides the grant.
    group.changed_by = lead
    person.changed_by = lead
    browser = http_for(editor)
    url = reverse("admin:auth_group_change", args=[group.pk])
    page = browser.get(url)
    assert page.status_code == 200
    form = page.context["adminform"].form
    assert form["name"].value() == initial_name
    data = page_data(form, name=name_after)

    def rename():
        saved = browser.post(url, data)
        assert saved.status_code == 302
        assert Group.objects.filter(pk=group.pk, name=name_after).exists()

    def grant(on_write=None):
        observed = []

        def at_membership(execute, sql, params, many, context):
            if sql.startswith(f"INSERT INTO {MEMBERSHIPS} "):
                observed.append(holds_audience())
                if on_write:
                    on_write()
            return execute(sql, params, many, context)

        with connection.execute_wrapper(at_membership):
            if side == "group-add":
                group.user_set.add(*recipients)
            elif side == "account-add":
                person.groups.add(group, extra_role, extra_custom)
            else:
                person.groups.set([*person.groups.all(), group, extra_role, extra_custom])
        (held_audience,) = observed
        return held_audience

    with ThreadPoolExecutor(max_workers=1) as pool:
        if order == "renamed before grant":
            pool.submit(in_thread(rename)).result(timeout=20)
            held_audience = grant()
        elif order == "rename under way":
            with transaction.atomic():
                rename()
                pending = submit_until_waiting(pool, grant)
            held_audience = pending.result(timeout=20)
        else:
            # The membership write is about to run, inside its normal transaction. The editor
            # need only wait for that transaction to finish; it needs no work from the grant.
            pending_rename = []

            def start_rename():
                pending_rename.append(submit_until_waiting(pool, rename))

            held_audience = grant(start_rename)
            (pending,) = pending_rename
            pending.result(timeout=20)

    rename_first = order != "grant under way"
    role_at_write = rename_first and name_after == role_name
    assert held_audience is (role_at_write or side != "group-add")
    assert sorted(group.user_set.values_list("pk", flat=True)) == reader_ids
    if side != "group-add":
        assert {extra_role.pk, extra_custom.pk} <= set(person.groups.values_list("pk", flat=True))
    assert reading.assigned_people(document) == (
        set(reader_ids) if name_after == role_name else set()
    )
    assert sorted(
        ReadingRequest.objects.filter(version=version).values_list("person_id", flat=True)
    ) == (reader_ids if role_at_write else [])
    events = asked_events(document)
    assert len(events) == int(role_at_write)
    if role_at_write:
        (event,) = events
        assert event.actor_id == lead.pk
        assert event.after["roles"] == [role_name]
        assert event.after["people"] == reader_ids
    changed = AuditEvent.objects.get(action="group.updated", object_id=str(group.pk))
    assert changed.actor_id == editor.pk
    assert (changed.before["name"], changed.after["name"]) == (initial_name, name_after)
