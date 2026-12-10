"""Check the Reading paragraph's gate-order statement against two ordinary group-page saves."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import connection, transaction
from django.urls import reverse

from accounts.acting import ACCESS_GATE, INT4
from core.models import AuditEvent

from .test_concurrency import in_thread
from .test_review_reading_roles_round1_transactions import browser
from .test_review_reading_roles_round3_transactions import assert_blocked_by_this_transaction


@pytest.mark.django_db(transaction=True)
def test_group_page_gate_order_when_another_save_adds_a_permission(make_user, settings):
    member = make_user("rotation-member")
    group = Group.objects.create(name="Rotation")
    member.groups.add(group)
    first = make_user("first-editor", is_staff=True, is_superuser=True)
    second = make_user("second-editor", is_staff=True, is_superuser=True)
    grant, rename = browser(first), browser(second)
    url = reverse("admin:auth_group_change", args=[group.pk])
    permission = Permission.objects.get(codename="approve_policies")
    opened = rename.get(url)
    assert opened.status_code == 200
    posted = {
        "name": "Day rotation",
        "permissions": opened.context["adminform"].form["permissions"].value(),
    }
    announced = Queue()
    acquisitions = []

    def save_rename():
        def observe(execute, sql, params, many, context):
            is_group = 'FROM "auth_group"' in sql and "FOR NO KEY UPDATE" in sql
            is_gate = "pg_advisory_xact_lock(" in sql and list(params or ()) == [
                ACCESS_GATE,
                member.pk % INT4,
            ]
            if is_group:
                announced.put(connection.connection.info.backend_pid)
            result = execute(sql, params, many, context)
            if is_group:
                acquisitions.append("group row")
            if is_gate:
                acquisitions.append("member gate")
            return result

        with connection.execute_wrapper(observe):
            return rename.post(url, posted)

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert (
                grant.post(url, {"name": group.name, "permissions": [permission.pk]}).status_code
                == 302
            )
            pending = pool.submit(in_thread(save_rename))
            assert_blocked_by_this_transaction(pending, announced)
        assert pending.result(timeout=15).status_code == 302

    assert group.user_set.get() == member
    assert not group.permissions.exists()
    event = AuditEvent.objects.get(actor=second, action="group.updated", object_id=str(group.pk))
    assert event.before["permissions"] == ["accounts.approve_policies"]
    assert event.after["permissions"] == []
    assert {"group row", "member gate"} <= set(acquisitions)
    guide = " ".join((settings.BASE_DIR / "docs/architecture.md").read_text().split())
    claim = (
        "The role group page takes its members' gates, when it takes a permission away, "
        "before its one group's row."
    )
    assert claim not in guide or acquisitions.index("member gate") < acquisitions.index(
        "group row"
    ), f"The group page removed the concurrent grant. Observed lock order: {acquisitions}."
