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
from clients.models import Client
from core import dashboards
from teams.models import TeamMembership, ensure_default_team
from tests.test_dashboard import switch_on

pytestmark = pytest.mark.django_db


def board_url(key):
    return reverse("dashboard", query={"dashboard": key})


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
