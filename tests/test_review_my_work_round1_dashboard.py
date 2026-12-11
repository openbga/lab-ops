"""Dashboard reading, row failure recovery, board selection and the organization list."""

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

import pytest
from django.db import connection, connections
from django.urls import reverse

from clients.models import Client, ClientContact, OrganizationType
from core import dashboards
from core.models import LabModule

pytestmark = pytest.mark.django_db


def row(response, key):
    return next(item for item in response.context["queues"] if item.row.key == key)


@pytest.mark.django_db(transaction=True)
def test_database_error_leaves_later_rows_navigation_and_session_usable(client, staff, caplog):
    reader = staff("queue-reader", "account_manager")
    Client.objects.create(name="Example Coastal Practice")
    client.force_login(reader)
    path = reverse("dashboard")
    marker = "synthetic nonnumeric value"

    def fail_unassigned(execute, sql, params, many, execution_context):
        if 'COUNT(DISTINCT "desk_servicerequest"' in sql and '."assignee_id" IS NULL' in sql:
            # A real statement fails in the row's savepoint, with a value in PostgreSQL's error.
            return execute("SELECT CAST(%s AS integer)", [marker], False, execution_context)
        return execute(sql, params, many, execution_context)

    with connection.execute_wrapper(fail_unassigned), caplog.at_level(logging.INFO):
        response = client.get(path)

    assert response.status_code == 200
    assert [item.row.key for item in response.context["queues"] if item.failed] == ["unassigned"]
    assert row(response, "no-contact").count == 1
    assert row(response, "waiting-on-client").count == 0
    assert response.context["queues_clear"] is False
    assert b"It could not be counted this time." in response.content
    assert marker not in response.text and marker not in caplog.text
    [warning] = [r for r in caplog.records if r.name == "core.dashboards"]
    assert warning.args == ("unassigned", "DataError")
    assert warning.exc_info is None and warning.exc_text is None
    assert client.session["_auth_user_id"] == str(reader.pk)
    destination = reverse("clients:client-list")
    assert f'href="{destination}"' in response.text
    assert client.get(destination).status_code == 200
    assert row(client.get(path), "unassigned").count == 0


@pytest.mark.django_db(transaction=True)
def test_page_keeps_its_reading_when_a_second_connection_commits(client, staff):
    client.force_login(staff("snapshot-reader", "account_manager"))
    path = reverse("dashboard")
    record = Client.objects.create(name="Example Foothill Practice")

    def add_contact():
        try:
            ClientContact.objects.create(
                client_id=record.pk, name="Example contact", email="contact@example.invalid"
            )
        finally:
            connections.close_all()

    original = dashboards.count_row

    def count_and_add_contact(declared, reading):
        counted = original(declared, reading)
        if declared.key == "my-open":
            # The first row was read. Commit before the no-contact row is counted.
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(add_contact).result(timeout=15)
        return counted

    with patch.object(dashboards, "count_row", count_and_add_contact):
        first = client.get(path)
    assert row(first, "no-contact").count == 1
    second = client.get(path)
    assert row(second, "no-contact").count == 0
    assert second.context["queues_clear"]
    for response in (first, second):
        assert {"no-store", "no-cache"} <= set(response["Cache-Control"].split(", "))


def test_landing_and_tabs_only_consider_available_boards(client, staff, monkeypatch):
    # A second declaration exercises the promised tab/landing behavior without a new app route.
    extra = replace(
        dashboards.MY_WORK,
        key="test-supervision",
        title="Example supervisor dashboard",
        modules=("documents",),
        audience=lambda reading: "supervisor" in reading.roles,
        lands_for=("supervisor",),
    )
    monkeypatch.setattr(dashboards, "DASHBOARDS", (dashboards.MY_WORK, extra))
    path = reverse("dashboard")
    client.force_login(staff("tab-supervisor", "supervisor"))
    assert client.get(path, {"dashboard": extra.key}).status_code == 404
    LabModule.objects.create(key="documents", is_enabled=True)
    default = client.get(path)
    assert default.context["board"] == extra
    assert [tab["current"] for tab in default.context["tabs"]] == [False, True]
    selected = client.get(default.context["tabs"][0]["url"])
    assert selected.context["board"] == dashboards.MY_WORK
    assert [tab["current"] for tab in selected.context["tabs"]] == [True, False]
    assert 'aria-label="Dashboards"' in selected.text
    client.force_login(staff("tab-technician", "technical"))
    assert client.get(path, {"dashboard": extra.key}).status_code == 404
    only = client.get(path)
    assert only.context["board"] == dashboards.MY_WORK
    assert only.context["tabs"] == []


def test_organizations_without_contacts_keep_search_sort_filters_and_paging(client, staff):
    client.force_login(staff("directory-reader", "client_services"))
    practice = {"state": "NY", "organization_type": OrganizationType.PRACTICE}
    names = [f"Example Branch {n:02}" for n in range(32)]
    organizations = Client.objects.bulk_create([Client(name=name, **practice) for name in names])
    ClientContact.objects.create(
        client=organizations[-1], name="First", email="contact@example.invalid", is_active=False
    )
    ClientContact.objects.create(
        client=organizations[-1], name="Second", email="contact@example.invalid", is_active=False
    )
    has_contact = Client.objects.create(name="Example Branch Has Contact", **practice)
    ClientContact.objects.create(
        client=has_contact, name="Current contact", email="contact@example.invalid"
    )
    ClientContact.objects.create(
        client=has_contact, name="Former contact", email="contact@example.invalid", is_active=False
    )
    Client.objects.create(name="Example Branch Closed", is_active=False, **practice)
    Client.objects.create(
        name="Example Branch Other State", state="WA", organization_type="practice"
    )
    Client.objects.create(name="Example Branch Other Type", state="NY", organization_type="other")
    Client.objects.create(name="West Example", **practice)

    counted = row(client.get(reverse("dashboard")), "no-contact")
    assert counted.count == len(names) + 3
    assert client.get(counted.url).context["page_obj"].paginator.count == counted.count
    path = reverse("clients:client-list")
    filters = {
        "active": "yes",
        "contacts": "none",
        "state": "NY",
        "organization_type": "practice",
        "q": "eXamPle BRanCH",
        "sort": "-name",
        "per_page": "25",
        "page": "2",
    }
    second = client.get(path, filters).context["page_obj"]
    assert second.paginator.count == len(names)
    assert [org.name for org in second] == sorted(names, reverse=True)[25:]
    large = client.get(path, {**filters, "per_page": "50", "page": "1"}).context["page_obj"]
    assert [org.name for org in large] == sorted(names, reverse=True)
    invalid = client.get(path, {**filters, "contacts": "unknown"})
    assert "contacts" in invalid.context["filter_form"].errors
    assert invalid.context["page_obj"].paginator.count == 0
    assert client.get(path, {**filters, "per_page": "26"}).status_code == 400


@pytest.mark.django_db(transaction=True)
def test_error_building_one_rows_overdue_condition_keeps_the_dashboard_usable(
    client, staff, monkeypatch, caplog
):
    """Fault injection at the calculation of a part, before its aggregate reaches PostgreSQL."""
    client.force_login(staff("calculation-reader", "technical"))
    LabModule.objects.create(key="nonconformance", is_enabled=True)

    def unavailable_condition():
        raise ValueError("Example unavailable action state")

    monkeypatch.setattr(dashboards, "_open_capa_action", unavailable_condition)
    client.raise_request_exception = False
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    assert [item.row.key for item in response.context["queues"] if item.failed] == ["capa-actions"]
    assert (
        row(response, "corrective-actions").count == row(response, "waiting-on-client").count == 0
    )
    assert b"It could not be counted this time." in response.content
    [warning] = [r for r in caplog.records if r.name == "core.dashboards"]
    assert warning.args == ("capa-actions", "ValueError")
