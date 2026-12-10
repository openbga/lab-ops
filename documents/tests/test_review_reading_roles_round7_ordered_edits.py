"""Observe the locks used by account saves and ordered group edits on two connections."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Queue
from threading import Event

import pytest
from django.contrib.auth.models import Group
from django.db import connection, transaction

from accounts.acting import ACCESS_GATE, INT4
from accounts.models import User
from accounts.setup import setup_lab
from core.models import AuditEvent

from .test_concurrency import in_thread
from .test_reading_roles_round6_resolution import visit
from .test_review_reading_roles_round1_transactions import browser, drawn_page
from .test_review_reading_roles_round6_transactions import removal_page
from .test_review_reading_round1_writers import wait_for_finish_or_block
from .test_review_reviews_round1_concurrent import backend_pid

ROUND7_LIMIT = (
    "Documented limit (docs/architecture.md, Reading): a transaction that holds a group's row "
    "for a rename or a permission edit and then takes an account's gate or gives a role can "
    "deadlock with the account page and setup_lab"
)


def observe_writer(pool, work):
    pids = Queue()

    def run():
        pids.put(backend_pid())
        return work()

    future = pool.submit(in_thread(run))
    pid = pids.get(timeout=10)
    wait_for_finish_or_block(future, pid, backend_pid())
    return future, pid


def has_member_gate(pid, member, *, granted):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT FROM pg_locks WHERE pid = %s AND locktype = 'advisory' "
            "AND classid = %s AND objid = %s AND objsubid = 2 "
            "AND mode = 'ExclusiveLock' AND granted = %s)",
            [pid, ACCESS_GATE, member.pk % INT4, granted],
        )
        return cursor.fetchone()[0]


def current_query(pid):
    with connection.cursor() as cursor:
        cursor.execute("SELECT query FROM pg_stat_activity WHERE pid = %s", [pid])
        row = cursor.fetchone()
        return row[0] if row else ""


# Review round 7, finding 1 (Medium): kept as a strict expected failure. The ordered group
# edits rename one group and then remove a permission from another in one transaction.
@pytest.mark.xfail(strict=True, reason=ROUND7_LIMIT)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("writer", ["account page", "setup_lab"])
def test_ordered_group_edits_and_role_grant_agree_on_the_members_gate(writer, make_user):
    member = make_user("rotating-reader")
    owner = make_user("account-editor", is_superuser=True, is_staff=True)
    editor = make_user("group-editor", is_superuser=True, is_staff=True)
    older = Group.objects.create(name="Morning desk")
    later = Group.objects.create(name="Permission reviewers")
    assert older.pk < later.pk
    member.groups.add(older, later)
    setup_lab(username=owner.username, lab_name="Rotation laboratory")
    role = Group.objects.get(name="account_manager")
    if writer == "account page":
        give_role = drawn_page(owner, member, groups=[older.pk, later.pk, role.pk])
    else:
        give_role = partial(setup_lab, username=member.username, roles=[role.name])
    group_page = browser(editor)
    remove_permission = removal_page(editor, later)

    # Observe a role grant while a single rename is open. Release the rename before doing
    # any further group work so that the two normal writes can finish.
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            visit(group_page, older, "Early desk")
            grant, pid = observe_writer(pool, give_role)
            query = current_query(pid) if not grant.done() else ""
            gate_before_group = (
                '"auth_group"' in query
                and "FOR SHARE" in query
                and has_member_gate(pid, member, granted=True)
            )
        result = grant.result(timeout=15)
    if writer == "account page":
        assert result.status_code == 302
    else:
        assert result.changed
    assert member.groups.filter(pk=role.pk).exists()

    # In a separate run, observe the two group pages beside a name-only account edit.
    # The rename and permission removal visit groups in increasing primary-key order.
    rename_completed = Event()

    def edit_groups():
        with transaction.atomic():
            visit(group_page, older, "Day desk")
            rename_completed.set()
            return remove_permission()

    name_only = drawn_page(owner, member, first_name="Alex")
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert name_only().status_code == 302
            edits, pid = observe_writer(pool, edit_groups)
            group_before_gate = rename_completed.is_set() and has_member_gate(
                pid, member, granted=False
            )
        assert edits.result(timeout=15).status_code == 302
    older.refresh_from_db()
    assert older.name == "Day desk"
    assert not later.permissions.exists()
    assert AuditEvent.objects.filter(
        actor=editor, action="group.updated", object_id=str(later.pk)
    ).exists()
    assert not (gate_before_group and group_before_gate), (
        f"{writer} held the member's access gate while waiting for the older group. "
        "The ordered group edits held that older group while waiting for the same member's gate."
    )


@pytest.mark.django_db(transaction=True)
# Review round 7, finding 2 (Medium): the same-account case is kept as a strict expected
# failure. The group editor renames a group and then gives a role in one transaction.
@pytest.mark.parametrize(
    "same_member",
    [
        pytest.param(True, marks=pytest.mark.xfail(strict=True, reason=ROUND7_LIMIT)),
        False,
    ],
    ids=["same account", "different account"],
)
def test_custom_account_save_and_group_edit_agree_on_the_recipient_row(make_user, same_member):
    member = make_user("afternoon-reader")
    role_recipient = member if same_member else make_user("night-reader")
    owner = make_user("membership-editor", is_superuser=True, is_staff=True)
    editor = make_user("rotation-editor", is_superuser=True, is_staff=True)
    retained = Group.objects.create(name="Rotation")
    added = Group.objects.create(name="Cover")
    role = Group.objects.create(name="account_manager")
    member.groups.add(retained)
    assert retained.pk < added.pk < role.pk

    group_page = browser(editor)
    page = drawn_page(owner, member, groups=[retained.pk, added.pk])
    account_written = Event()
    account_table = connection.ops.quote_name(User._meta.db_table)

    def record_update(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if sql.startswith(f"UPDATE {account_table} SET ") and '"username"' in sql:
            account_written.set()
        return result

    def save_custom():
        with connection.execute_wrapper(record_update):
            return page()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            visit(group_page, retained, "Early rotation")
            change, pid = observe_writer(pool, save_custom)
            query = current_query(pid) if not change.done() else ""
            row_before_group = (
                account_written.is_set() and '"auth_group"' in query and "FOR SHARE" in query
            )
        assert change.result(timeout=15).status_code == 302

    # Measure the other order after the first run has committed. A name-only account save
    # makes no group changes and can finish independently of the group editor.
    name_only = drawn_page(owner, member, last_name="Example")
    membership_written = Event()

    def edit_and_grant():
        with transaction.atomic():
            visit(group_page, retained, "Late rotation")
            role_recipient.groups.add(role)
            membership_written.set()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert name_only().status_code == 302
            edits, pid = observe_writer(pool, edit_and_grant)
            query = current_query(pid) if not edits.done() else ""
            group_before_row = membership_written.is_set() and query.strip().upper() == "COMMIT"
            if not same_member:
                assert edits.done(), "A grant to another account should commit independently"
        edits.result(timeout=15)
    assert role_recipient.groups.filter(pk=role.pk).exists()
    expected = {"Late rotation", added.name}
    if same_member:
        expected.add(role.name)
    assert set(member.groups.values_list("name", flat=True)) == expected
    assert not (row_before_group and group_before_row), (
        "The custom-only form had updated the recipient when it waited for the retained group. "
        "The group editor had renamed that group and given a role when its COMMIT waited "
        "for the same recipient's account save."
    )
