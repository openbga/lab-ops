"""Observe an account writer waiting for a single group rename during its audit."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Queue

import pytest
from django.contrib.auth.models import Group
from django.db import connection, transaction
from django.urls import reverse

from accounts.setup import setup_lab
from core.models import AuditEvent

from .test_concurrency import in_thread
from .test_reading_roles_round1_resolution import AUDIENCE_HIGH, AUDIENCE_LOW
from .test_review_reading_roles_round1_transactions import browser, drawn_page
from .test_review_reading_roles_round2_signals import holds_audience
from .test_review_reviews_round1_concurrent import backend_pid, wait_for_blocker


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("writer", ["account page", "setup"])
def test_waiting_for_the_old_group_preserves_group_row_order(writer, make_user):
    """The paired group edit visits the old group first. Observe the account side of that order."""
    editor = make_user("group-editor", is_staff=True, is_superuser=True)
    recipient = make_user("rotation-reader")
    old = Group.objects.create(name="Morning desk")
    recipient.groups.add(old)
    if writer == "account page":
        new = Group.objects.create(name="Evening desk")
        owner = make_user("account-editor", is_staff=True, is_superuser=True)
        save = drawn_page(owner, recipient, groups=[new.pk])
        action = "account.updated"
    else:
        setup_lab(username=editor.username, lab_name="Rotation laboratory")
        new = Group.objects.get(name="technical")
        save = partial(setup_lab, username=recipient.username, roles=[new.name])
        action = "setup.account_roles_added"
    assert old.pk < new.pk
    http = browser(editor)
    url = reverse("admin:auth_group_change", args=[old.pk])
    renamed = "Day desk"
    pid = Queue()
    held_groups = set()
    pending_names = ()

    def write_account():
        def observe(execute, sql, params, many, context):
            nonlocal pending_names
            if not ('"auth_group"' in sql and "ANY(%s)" in sql and "FOR SHARE" in sql):
                return execute(sql, params, many, context)
            pending_names = tuple(params[0])
            result = execute(sql, params, many, context)
            # This SELECT returned; its group rows stay held until the account write commits.
            held_groups.update(pending_names)
            pending_names = ()
            return result

        pid.put(backend_pid())
        with connection.execute_wrapper(observe):
            return save()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert http.post(url, {"name": renamed, "permissions": []}).status_code == 302
            pending = pool.submit(in_thread(write_account))
            wait_for_blocker(pid.get(timeout=10), backend_pid())
            new_held_while_waiting = old.pk in pending_names and new.pk in held_groups
        saved = pending.result(timeout=15)

    if writer == "account page":
        assert saved.status_code == 302
        expected = [new.name]
    else:
        assert saved.changed
        expected = sorted([renamed, new.name])
    assert sorted(recipient.groups.values_list("name", flat=True)) == expected
    event = AuditEvent.objects.get(action=action, object_id=str(recipient.pk))
    assert event.before["groups"] == [renamed]
    assert event.after["groups"] == expected
    assert not new_held_while_waiting, (
        f"The {writer} writer held the later group's name FOR SHARE while waiting for the "
        "earlier group's rename. A group editor visits those rows in the opposite order."
    )


@pytest.mark.django_db(transaction=True)
def test_mixed_account_save_and_group_edit_with_role_grant_have_compatible_lock_order(make_user):
    """Observe the account's wait, then record the combined editor's order in a separate run."""
    editor = make_user("label-editor", is_staff=True, is_superuser=True)
    owner = make_user("membership-editor", is_staff=True, is_superuser=True)
    recipient = make_user("morning-reader")
    colleague = make_user("afternoon-reader")
    shift = Group.objects.create(name="Rotation desk")
    role = Group.objects.create(name="account_manager")
    http = browser(editor)
    url = reverse("admin:auth_group_change", args=[shift.pk])
    page = drawn_page(owner, recipient, groups=[shift.pk, role.pk])
    pid = Queue()

    def save():
        pid.put(backend_pid())
        return page()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert http.post(url, {"name": "Morning desk", "permissions": []}).status_code == 302
            pending = pool.submit(in_thread(save))
            account_pid = pid.get(timeout=10)
            wait_for_blocker(account_pid, backend_pid())
            with connection.cursor() as cursor:
                cursor.execute("SELECT query FROM pg_stat_activity WHERE pid = %s", [account_pid])
                waiting_query = cursor.fetchone()[0]
                assert '"auth_group"' in waiting_query and "FOR SHARE" in waiting_query
                cursor.execute(
                    "SELECT EXISTS (SELECT FROM pg_locks WHERE pid = %s AND locktype = 'advisory' "
                    "AND classid = %s AND objid = %s AND objsubid = 1 "
                    "AND mode = 'ExclusiveLock' AND granted)",
                    [account_pid, AUDIENCE_HIGH, AUDIENCE_LOW],
                )
                audience_held_during_name_wait = cursor.fetchone()[0]
        assert pending.result(timeout=15).status_code == 302

    # The combined editor runs by itself. The preceding account save has already committed.
    with transaction.atomic():
        assert http.post(url, {"name": "Evening desk", "permissions": []}).status_code == 302
        held_after_group_edit = holds_audience()
        colleague.groups.add(role)
        acquired_with_grant = not held_after_group_edit and holds_audience()

    assert set(recipient.groups.values_list("pk", flat=True)) == {shift.pk, role.pk}
    assert colleague.groups.filter(pk=role.pk).exists()
    assert not (audience_held_during_name_wait and acquired_with_grant), (
        "The mixed account save held the reading lock while waiting for the custom group's name. "
        "The combined group edit acquired the reading lock after writing that same group's name."
    )
