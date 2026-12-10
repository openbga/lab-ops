"""Cases next to the sixth review round's findings on reading assignments to roles: a change that
names an account's groups holds them all in one reading in id order before it writes a
membership, and the account page giving a role holds them before the lock on who is asked. Each
case overlaps two real transactions, where the earlier order let PostgreSQL refuse one of them as
a deadlock: both now finish. Synthetic data only."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Queue

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import transaction
from django.urls import reverse

from accounts.setup import setup_lab
from core.models import AuditEvent

from .test_concurrency import in_thread
from .test_review_reading_roles_round1_transactions import browser, drawn_page
from .test_review_reviews_round1_concurrent import backend_pid, wait_for_blocker

pytestmark = pytest.mark.django_db(transaction=True)


def visit(http, group, name=None):
    """A save of the group's page: a rename, or for a laboratory role (its name cannot change) a
    capability granted. Either holds the group's row until the transaction ends."""
    grant = Permission.objects.get(codename="view_group")
    data = {"permissions": [grant.pk]}
    if name is not None:
        data["name"] = name
    assert http.post(reverse("admin:auth_group_change", args=[group.pk]), data).status_code == 302


def overlapping(write, holding, then):
    """`holding` runs in an open transaction; `write` starts on another connection and waits
    for it; `then` runs in that same open transaction. Returns what `write` returned."""
    pid = Queue()

    def started():
        pid.put(backend_pid())
        return write()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            holding()
            pending = pool.submit(in_thread(started))
            wait_for_blocker(pid.get(timeout=10), backend_pid())
            then()
        return pending.result(timeout=20)


@pytest.mark.parametrize("newer", ["custom group", "laboratory role"])
def test_page_replacing_an_older_group_while_an_editor_visits_both_in_turn(make_user, newer):
    """The account page swaps an older group for a newer one while a colleague saves the older
    group's page and then the newer one's, in one transaction."""
    editor = make_user("rotation-group-editor", is_staff=True, is_superuser=True)
    owner = make_user("rotation-account-editor", is_staff=True, is_superuser=True)
    person = make_user("rotation-member")
    older = Group.objects.create(name="Morning desk")
    person.groups.add(older)
    later = Group.objects.create(name="Evening desk" if newer == "custom group" else "technical")
    assert older.pk < later.pk
    save = drawn_page(owner, person, groups=[later.pk])
    http = browser(editor)

    saved = overlapping(
        save,
        lambda: visit(http, older, "Day desk"),
        lambda: visit(http, later, "Night desk" if newer == "custom group" else None),
    )

    assert saved.status_code == 302
    later.refresh_from_db()
    assert list(person.groups.values_list("pk", flat=True)) == [later.pk]
    event = AuditEvent.objects.get(action="account.updated", object_id=str(person.pk))
    assert (event.before["groups"], event.after["groups"]) == (["Day desk"], [later.name])


def test_setup_giving_a_role_while_an_editor_visits_an_older_group_then_the_role(make_user):
    """setup_lab gives an existing account a role while a colleague saves the page of a group the
    account holds (older) and then the role group's, in one transaction."""
    editor = make_user("setup-group-editor", is_staff=True, is_superuser=True)
    person = make_user("setup-member")
    older = Group.objects.create(name="Morning desk")
    person.groups.add(older)
    setup_lab(username=editor.username, lab_name="Rotation laboratory")
    role = Group.objects.get(name="technical")
    assert older.pk < role.pk
    http = browser(editor)

    result = overlapping(
        partial(setup_lab, username=person.username, roles=["technical"]),
        lambda: visit(http, older, "Day desk"),
        lambda: visit(http, role),
    )

    assert result.changed
    assert sorted(person.groups.values_list("name", flat=True)) == ["Day desk", "technical"]
    assert role.permissions.filter(codename="view_group").exists()
    event = AuditEvent.objects.get(action="setup.account_roles_added", object_id=str(person.pk))
    assert event.before["groups"] == ["Day desk"]
    assert event.after["groups"] == ["Day desk", "technical"]


@pytest.mark.parametrize("order", ["custom group first", "role first"])
def test_page_giving_a_role_and_a_custom_group_while_that_group_is_renamed_and_a_role_given(
    make_user, order
):
    """The account page gives a role and a custom group while another change renames that custom
    group and then gives the role to someone else, in one transaction."""
    owner = make_user("mixed-account-editor", is_staff=True, is_superuser=True)
    editor = make_user("mixed-group-editor", is_staff=True, is_superuser=True)
    person = make_user("mixed-member")
    colleague = make_user("mixed-colleague")
    if order == "custom group first":
        shift = Group.objects.create(name="Rotation desk")
        role = Group.objects.create(name="account_manager")
    else:
        role = Group.objects.create(name="account_manager")
        shift = Group.objects.create(name="Rotation desk")
    save = drawn_page(owner, person, groups=[shift.pk, role.pk])
    http = browser(editor)

    saved = overlapping(
        save,
        lambda: visit(http, shift, "Morning desk"),
        lambda: colleague.groups.add(role),
    )

    assert saved.status_code == 302
    assert set(person.groups.values_list("pk", flat=True)) == {shift.pk, role.pk}
    assert colleague.groups.filter(pk=role.pk).exists()
    event = AuditEvent.objects.get(action="account.updated", object_id=str(person.pk))
    assert sorted(event.after["groups"]) == ["Morning desk", "account_manager"]
