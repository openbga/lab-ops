"""An account form and a group-name edit on two connections. All records are synthetic."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from queue import Queue
from threading import Event

import pytest
from django.contrib.auth.models import Group
from django.db import connection, transaction
from django.http import HttpResponse
from django.urls import reverse

from accounts.models import User
from accounts.tests.test_admin import add_user
from core.models import AuditEvent
from documents import reading
from documents.models import ReadingRequest, Version

from .test_concurrency import in_thread
from .test_reading_roles import assign_role
from .test_review_reading_roles_round1_transactions import browser, drawn_page
from .test_review_reviews_round1_concurrent import backend_pid, wait_for_blocker
from .test_reviews import in_effect, new_document

pytestmark = pytest.mark.django_db(transaction=True)
TABLE = connection.ops.quote_name(User._meta.db_table)
MEMBERS = connection.ops.quote_name(User.groups.through._meta.db_table)
GROUPS = connection.ops.quote_name(Group._meta.db_table)
RENAMED = "Morning reception"
USERNAME = "rotation-account"

CASES = [
    "add custom",
    "remove custom",
    "remove lab role",
    "retain lab role",
    "remove last",
    "replace custom",
    "mixed role first",
    "mixed role last",
    "create role first",
    "create role last",
]


@dataclass
class AccountChange:
    owner: User
    editor: User
    person: User | None
    before: list[Group]
    posted: list[Group]
    edited: Group
    save: Callable[[], HttpResponse]
    rename: Callable[[], HttpResponse]
    gives_role: bool
    old_label: str
    version: Version

    @property
    def early(self):
        return self.person is not None and self.gives_role

    def check_result(self, *, rename_committed_first):
        person = User.objects.get(username=USERNAME)
        assert person.first_name == ("Alex" if self.person else "")
        assert set(person.groups.values_list("pk", flat=True)) == {
            group.pk for group in self.posted
        }
        action = "account.updated" if self.person else "account.created"
        saved = AuditEvent.objects.get(action=action, object_id=str(person.pk))
        assert saved.actor_id == self.owner.pk
        label = RENAMED if rename_committed_first else self.old_label

        def names(groups):
            return sorted(label if group.pk == self.edited.pk else group.name for group in groups)

        if self.person:
            assert saved.before["groups"] == names(self.before)
            assert saved.before["first_name"] == "Original"
            assert saved.after["first_name"] == "Alex"
        else:
            assert saved.before == {}
        assert saved.after["groups"] == names(self.posted)
        changed = AuditEvent.objects.get(action="group.updated", object_id=str(self.edited.pk))
        assert changed.actor_id == self.editor.pk
        assert (changed.before["name"], changed.after["name"]) == (self.old_label, RENAMED)
        assert Group.objects.get(pk=self.edited.pk).name == RENAMED
        requested = ReadingRequest.objects.filter(version=self.version, person=person)
        assert requested.count() == int(self.gives_role)
        asked = AuditEvent.objects.filter(
            action="document.reading_asked", after__people__contains=[person.pk]
        )
        assert list(asked.values_list("actor_id", flat=True)) == (
            [self.owner.pk] if self.gives_role else []
        )


@pytest.fixture
def change(operation, module_on, lead, director, team, pdf, make_user):
    owner = make_user("account-owner", is_staff=True, is_superuser=True)
    editor = make_user("group-owner", is_staff=True, is_superuser=True)
    doc = new_document(lead, team)
    version = in_effect(lead, director, doc, pdf)
    assign_role(lead, doc, "account_manager")
    retained = Group.objects.create(name="Retained shift")
    previous = Group.objects.create(name="Leaving shift")
    if operation.endswith("role first"):
        role = Group.objects.create(name="account_manager")
    new = Group.objects.create(name="Joining shift")
    if not operation.endswith("role first"):
        role = Group.objects.create(name="account_manager")
    if operation.endswith(("role first", "role last")):
        assert (role.pk < new.pk) == operation.endswith("role first")

    before = [retained, previous]
    if operation == "add custom":
        before, posted, edited = [retained], [new, retained], retained
    elif operation == "remove custom":
        posted, edited = [retained], previous
    elif operation in {"remove lab role", "retain lab role"}:
        # Both cases start with a laboratory role and give no new one.
        existing_role = Group.objects.get(name="technical")
        before = [existing_role, retained]
        posted = [retained] if operation == "remove lab role" else [retained, existing_role, new]
        edited = retained
    elif operation == "remove last":
        before, posted, edited = [previous], [], previous
    elif operation == "replace custom":
        posted, edited = [new, retained], new
    elif operation == "unchanged":
        posted, edited = list(before), retained
    else:
        posted, edited = [new, role, retained], new
    # A real add form creates the account before saving its memberships; no prior groups exist.
    if operation.startswith("create"):
        before, person = [], None
        save = partial(
            add_user,
            browser(owner),
            username=USERNAME,
            email="new-rotation@example.invalid",
            groups=[g.pk for g in posted],
        )
    else:
        person = make_user(USERNAME, first_name="Original")
        person.groups.add(*before)
        save = drawn_page(owner, person, first_name="Alex", groups=[g.pk for g in posted])
    group_browser = browser(editor)
    url = reverse("admin:auth_group_change", args=[edited.pk])
    assert group_browser.get(url).status_code == 200
    rename = partial(group_browser.post, url, {"name": RENAMED, "permissions": []})
    return AccountChange(
        owner,
        editor,
        person,
        before,
        posted,
        edited,
        save,
        rename,
        role in posted,
        edited.name,
        version,
    )


@pytest.mark.parametrize("operation", CASES)
def test_pending_group_edit_places_first_name_lock_before_membership_write(change, operation):
    """The first wait contains every named group. A role on a change form waits before UPDATE."""
    reached_group = Queue()
    expected_ids = sorted({g.pk for g in [*change.before, *change.posted]})

    def save_account():
        writes = []

        def observe(execute, sql, params, many, context):
            if f"FROM {GROUPS}" in sql and sql.endswith("FOR SHARE"):
                reached_group.put(
                    (connection.connection.info.backend_pid, list(params[0]), tuple(writes))
                )
            value = execute(sql, params, many, context)
            if sql.startswith((f"UPDATE {TABLE} SET", f"INSERT INTO {TABLE} ")):
                writes.append("account")
            elif sql.startswith((f"INSERT INTO {MEMBERS} ", f"DELETE FROM {MEMBERS} ")):
                writes.append("membership")
            elif "pg_advisory_xact_lock(" in sql and list(params or ()) == [reading.AUDIENCE_LOCK]:
                writes.append("audience")
            return value

        with connection.execute_wrapper(observe):
            return change.save()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert change.rename().status_code == 302
            result = pool.submit(in_thread(save_account))
            pid, ids, earlier_writes = reached_group.get(timeout=15)
            wait_for_blocker(pid, backend_pid())
            assert ids == expected_ids
            assert earlier_writes == (() if change.early else ("account",))
        assert result.result(timeout=15).status_code == 302
    change.check_result(rename_committed_first=True)


@pytest.mark.parametrize("operation", [*CASES, "unchanged"])
def test_when_a_group_editor_can_save_after_the_account_row_is_written(change, operation):
    """Observe the same group edit from the other side, with only the account row written so far."""
    reached_account, proceed = Event(), Event()
    account_pid = Queue()
    group_pid = Queue()

    def save_account():
        def after_write(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if not reached_account.is_set() and sql.startswith(
                (f"UPDATE {TABLE} SET", f"INSERT INTO {TABLE} ")
            ):
                account_pid.put(connection.connection.info.backend_pid)
                reached_account.set()
                assert proceed.wait(timeout=30)
            return result

        with connection.execute_wrapper(after_write):
            return change.save()

    def group_edit():
        group_pid.put(backend_pid())
        return change.rename()

    with ThreadPoolExecutor(2) as pool:
        account = pool.submit(in_thread(save_account))
        try:
            assert reached_account.wait(timeout=15)
            group = pool.submit(in_thread(group_edit))
            if change.early:
                wait_for_blocker(group_pid.get(timeout=15), account_pid.get(timeout=15))
            else:
                assert group.result(timeout=15).status_code == 302
        finally:
            proceed.set()
        assert account.result(timeout=15).status_code == 302
        assert group.result(timeout=15).status_code == 302
    change.check_result(rename_committed_first=not change.early)


@pytest.mark.parametrize("operation", ["unchanged"])
def test_an_identity_only_edit_finishes_while_a_retained_group_is_being_renamed(change, operation):
    """Without a membership change the account audit may use the last committed group label."""
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert change.rename().status_code == 302
            assert pool.submit(in_thread(change.save)).result(timeout=15).status_code == 302
    change.check_result(rename_committed_first=False)
