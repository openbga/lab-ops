"""Setup grants and group edits on independent PostgreSQL connections, using synthetic groups."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Queue

import pytest
from django.contrib.auth.models import Group
from django.db import connection, transaction

from accounts.acting import ACCESS_GATE, INT4
from accounts.models import User
from accounts.setup import setup_lab
from core.models import AuditEvent

from .test_concurrency import in_thread
from .test_reading_roles import assign_role
from .test_reading_roles_round6_resolution import visit
from .test_review_reading_roles_round1_transactions import browser, drawn_page, one_asked
from .test_review_reading_roles_round2_signals import effective as effective
from .test_review_reading_roles_round6_renames import submit_until_waiting
from .test_review_reading_roles_round6_transactions import removal_page
from .test_review_reading_round1_writers import wait_for_finish_or_block
from .test_review_reviews_round1_concurrent import backend_pid

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("account", ["new", "existing"])
@pytest.mark.parametrize("first", ["setup", "group editor"])
def test_setup_records_multiple_roles_at_its_turn_with_an_ordered_group_editor(
    account, first, make_user, effective, lead
):
    doc, version = effective
    editor = make_user("setup-groups-editor", is_superuser=True, is_staff=True)
    custom = Group.objects.create(name="Morning coverage")
    setup_lab(username=editor.username, lab_name="Synthetic rotation laboratory")
    role_names = {"client_services", "account_manager"}
    role_groups = list(Group.objects.filter(name__in=role_names).order_by("pk"))
    assert len(role_groups) == 2
    username = "rotating-member"
    edit_groups = list(role_groups)
    if account == "existing":
        existing = make_user(username)
        existing.groups.add(custom)
        edit_groups.append(custom)
    assign_role(lead, doc, "account_manager")

    http = browser(editor)

    def edit_in_order():
        with transaction.atomic():
            for group in sorted(edit_groups, key=lambda row: row.pk):
                visit(http, group, "Daytime coverage" if group == custom else None)

    give_roles = partial(
        setup_lab,
        username=username,
        email="rotation@example.invalid",
        password="hillside field register 349",
        roles=sorted(role_names),
    )
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            if first == "setup":
                assert give_roles().changed
                pending = submit_until_waiting(pool, edit_in_order)
            else:
                edit_in_order()
                pending = submit_until_waiting(pool, give_roles)
        result = pending.result(timeout=20)
        if first == "group editor":
            assert result.changed

    reader = User.objects.get(username=username)
    event = AuditEvent.objects.get(
        actor=reader,
        action="setup.account_created" if account == "new" else "setup.account_roles_added",
        object_id=str(reader.pk),
    )
    before = set()
    current = set(role_names)
    if account == "existing":
        before.add("Morning coverage" if first == "setup" else "Daytime coverage")
        current.add("Daytime coverage")
    assert set(event.before.get("groups", [])) == before
    assert set(event.after["groups"]) == before | role_names
    assert set(reader.groups.values_list("name", flat=True)) == current
    assert all(group.permissions.filter(codename="view_group").exists() for group in edit_groups)
    one_asked(reader, version)


def test_custom_only_save_group_wait_guidance_includes_the_members_access_gate(make_user, settings):
    """A permission removal can wait on a retained member before the account row is updated."""
    account_editor = make_user("change-groups", is_staff=True, is_superuser=True)
    group_editor = make_user("change-permissions", is_staff=True, is_superuser=True)
    reader = make_user("day-reader")
    retained = Group.objects.create(name="Morning desk")
    added = Group.objects.create(name="Late desk")
    reader.groups.add(retained)
    remove_permission = removal_page(group_editor, retained)
    save_account = drawn_page(account_editor, reader, groups=[retained.pk, added.pk])
    worker_pid = Queue()
    account_table = connection.ops.quote_name(User._meta.db_table)

    def save_group():
        worker_pid.put(backend_pid())
        return remove_permission()

    with ThreadPoolExecutor(1) as pool:
        group_saves = []
        gate_waits = []

        def before_update(execute, sql, params, many, context):
            if sql.startswith(f"UPDATE {account_table} SET ") and params[-1] == reader.pk:
                pending = pool.submit(in_thread(save_group))
                group_saves.append(pending)
                pid = worker_pid.get(timeout=10)
                wait_for_finish_or_block(pending, pid, backend_pid())
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE pid = %s AND NOT granted "
                        "AND locktype = 'advisory' AND objsubid = 2 "
                        "AND classid = %s AND objid = %s)",
                        [pid, ACCESS_GATE, reader.pk % INT4],
                    )
                    gate_waits.append(cursor.fetchone()[0])
            return execute(sql, params, many, context)

        with connection.execute_wrapper(before_update):
            assert save_account().status_code == 302
        (saved_group,) = group_saves
        assert saved_group.result(timeout=15).status_code == 302

    assert set(reader.groups.all()) == {retained, added}
    assert not retained.permissions.exists()
    (waited_for_account_gate,) = gate_waits
    guide = " ".join((settings.BASE_DIR / "docs/architecture.md").read_text().split())
    overstatement = (
        "a save adding only custom groups holds up no save of the role group page "
        "until it names its groups, after the account's row is updated"
    )
    assert not (waited_for_account_gate and overstatement in guide), (
        "The group page waited on the account's access gate before the account UPDATE. "
        "The guide says a custom-only save holds up no group-page save until after the UPDATE."
    )
