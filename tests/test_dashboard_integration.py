"""Dashboard navigation follows the same permissions as the requested board in one reading."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import connection, connections
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import REVIEW_CAPABILITY
from approvals.tests.test_runtime import step, waiting
from clients.models import Client
from core import dashboards
from desk.services import STALE
from desk.story import happened_at
from request_forms.models import RequestTemplate
from request_forms.tests.test_values import staff_raise
from taxonomy.models import RequestCategory
from teams.models import TeamMembership, ensure_default_team
from tests.test_dashboard import switch_on
from ticket_tasks import services as tasks

pytestmark = pytest.mark.django_db


def board_url(key):
    return reverse("dashboard", query={"dashboard": key})


def test_my_work_counts_live_approvals_and_tasks_after_a_stale_decision(client, staff):
    reader = staff("approver", "technical")
    admin = staff("author", "admin")
    team = ensure_default_team()
    TeamMembership.objects.create(team=team, user=reader)
    group = RequestCategory.objects.create(key="examples", name="Example work")
    category = RequestCategory.objects.create(key="checks", name="Checks", parent=group)
    form = RequestTemplate.objects.create(key="checks", name="Checks", category=category)
    step(
        form,
        1,
        team=team,
        target_hours=1,
        conditions={"all": [{"field": "priority", "op": "eq", "value": "high"}]},
    )
    now = timezone.now()
    with happened_at(now - timedelta(days=2)):
        skipped = staff_raise(admin, form, {}, priority="normal")
        ticket = staff_raise(admin, form, {}, priority="high")
        task = tasks.add(
            actor=admin,
            ticket=ticket,
            expected_revision=ticket.revision,
            team=team,
            assignee=reader,
            title="Check the training record",
            due_date=timezone.localdate(),
        )
    assert skipped.approval_states.get().state == "skipped"
    ticket.refresh_from_db()
    earlier_revision = ticket.revision
    attempt = waiting(ticket)
    client.force_login(reader)

    def rows():
        page = client.get(board_url("my-work"))
        assert page.status_code == 200
        return {item.row.key: item for item in page.context["queues"]}

    due = rows()["due"]
    assert due.url == reverse("due:work")
    assert due.parts[0]["url"] == reverse("due:work", query={"overdue": "1"})
    assert due.count == due.parts[0]["count"] == 2
    for url in (due.url, due.parts[0]["url"]):
        assert {item["kind"] for item in client.get(url).context["items"]} == {
            "approval",
            "ticket-task",
        }

    for key, record in (("to-decide", attempt), ("my-tasks", task)):
        item = rows()[key]
        assert item.count == item.parts[0]["count"] == 1
        for url in (item.url, item.parts[0]["url"]):
            assert [row.pk for row in client.get(url).context["page_obj"]] == [record.pk]

    tasks.finish(
        actor=reader,
        ticket=ticket,
        task_id=task.pk,
        expected_revision=earlier_revision,
        outcome="cancelled",
        result="Already checked.",
    )
    decision_url = reverse("approvals:decide", args=[attempt.pk])
    decision = {
        "expected_revision": earlier_revision,
        "outcome": "declined",
        "reason": "Needs a new request.",
    }
    stale = client.post(decision_url, decision)
    assert stale.status_code == 200 and STALE in stale.text
    after = rows()
    assert after["due"].count == after["due"].parts[0]["count"] == 1
    assert after["to-decide"].count == 1
    assert after["my-tasks"].count == 0 and after["my-tasks"].tone == "neutral"

    ticket.refresh_from_db()
    assert (
        client.post(decision_url, {**decision, "expected_revision": ticket.revision}).status_code
        == 302
    )
    after = rows()
    assert after["due"].count == 0 and after["due"].oldest_at is None
    assert after["to-decide"].count == 0 and after["to-decide"].tone == "neutral"
    assert client.get(after["to-decide"].url).context["page_obj"].paginator.count == 0
    assert client.get(after["my-tasks"].url).context["page_obj"].paginator.count == 0


def test_one_account_can_change_duties_without_signing_out(client, staff, client_org):
    reader = staff("example-rotation", "technical")
    client.force_login(reader)
    home = reverse("dashboard")
    assert not client.get(home).context["tabs"]

    # Three independent assignments and a group grant, without any change in work role.
    duty = TeamMembership.objects.create(team=ensure_default_team(), user=reader, is_lead=True)
    client_org.account_owner = reader
    client_org.save()
    review = Permission.objects.get(content_type__app_label="accounts", codename=REVIEW_CAPABILITY)
    reader.user_permissions.add(review)
    approvers = Group.objects.create(name="Example approvers")
    approvers.permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="approve_forms")
    )
    reader.groups.add(approvers)
    switch_on("documents")
    response = client.get(home)
    assert response.context["board"].key == "my-work"
    granted = ["desk-oversight", "client-accounts", "quality-work", "records-review"]
    assert [t["url"] for t in response.context["tabs"]] == [
        board_url(key) for key in ["my-work", *granted]
    ]
    for key in granted:
        page = client.get(board_url(key))
        assert page.status_code == 200
        assert page.context["details"] is not None
        assert [t["url"] for t in page.context["tabs"] if t["current"]] == [board_url(key)]
        assert "no-store" in page["Cache-Control"]
    assert client.get(board_url("laboratory-setup")).status_code == 404

    duty.delete()
    Client.objects.filter(pk=client_org.pk).update(is_active=False)
    reader.groups.remove(approvers)
    CapabilityEnd.objects.create(
        user=reader, permission=review, ends_at=timezone.now() - timedelta(days=1)
    )
    assert not client.get(home).context["tabs"]
    for key in granted:
        assert client.get(board_url(key)).status_code == 404


@pytest.mark.django_db(transaction=True)
def test_owner_tabs_counts_and_detail_table_agree_during_reassignment(
    client, staff, client_org, monkeypatch
):
    reader = staff("example-owner", "technical")
    Client.objects.filter(pk=client_org.pk).update(account_owner=reader)
    client.force_login(reader)

    def reassign():
        try:
            Client.objects.filter(pk=client_org.pk).update(account_owner=None)
        finally:
            connections.close_all()

    original = dashboards.draw

    def change_after_rows(board, reading):
        rows = original(board, reading)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(reassign).result(timeout=15)
        return rows

    monkeypatch.setattr(dashboards, "draw", change_after_rows)
    url = board_url("client-accounts")
    response = client.get(url)
    assert response.status_code == 200
    assert client_org.name in response.text
    assert [item["pk"] for item in response.context["details"]["service"]] == [client_org.pk]
    assert client.get(url).status_code == 404


@pytest.mark.django_db(transaction=True)
def test_failure_in_an_extra_table_leaves_work_lists_usable(client, staff, monkeypatch, caplog):
    client.force_login(staff("example-table", "supervisor"))
    marker = "unavailable synthetic table"

    def fail(reading, params):
        with connection.cursor() as cursor:
            cursor.execute("SELECT CAST(%s AS integer)", [marker])

    broken = replace(
        next(b for b in dashboards.DASHBOARDS if b.key == "desk-oversight"), details=fail
    )
    monkeypatch.setattr(dashboards, "DASHBOARDS", (dashboards.MY_WORK, broken))
    page = client.get(reverse("dashboard"))
    assert page.status_code == 200
    assert "Additional figures could not be counted." in page.text
    assert page.context["queues"] and all(row.count == 0 for row in page.context["queues"])
    assert marker not in page.text and marker not in caplog.text
    assert client.get(page.context["queues"][0].url).status_code == 200


def test_new_organization_is_offered_only_on_client_work_pages(client, staff):
    client.force_login(staff("synthetic-admin", "admin"))
    switch_on("documents")
    create = reverse("clients:client-create")
    for key in ("my-work", "client-accounts", "desk-oversight", "laboratory-setup", "quality-work"):
        page = client.get(board_url(key))
        assert page.status_code == 200
        assert (f'href="{create}"' in page.text) == (key in {"my-work", "client-accounts"})
