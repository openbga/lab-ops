"""The Dashboard page (core.views.dashboard, core.dashboards): landing and role-based tabs,
which rows each account sees and why, rows that count nothing still show at zero, a row that cannot
be counted says so while the rest of the page shows (a real failing SQL statement included, and
nothing of the database's message reaches the log), and the page is counted afresh and never stored.
"""

import logging
import re

import pytest
from django.urls import reverse

from accounts.roles import ROLES
from clients.models import Client, ClientContact
from clients.permissions import MANAGE_ROLES
from core import dashboards
from core.models import LabModule
from jobs.models import JobSettings

pytestmark = pytest.mark.django_db

NO_CONTACT = "no-contact"
STATEMENT = b'role="status">Nothing is waiting for you right now.</p>'
EVERYONE = {
    "my-open",
    "to-decide",
    "my-tasks",
    "due",
    "waiting-for-answer",
    "unassigned",
    "complaints-undecided",
    "waiting-on-client",
}
MODULE_WORK = {
    "nonconformance": {
        "corrective-action",
        "capa-action",
        "capa-check",
        "proficiency-sign",
        "risk-review",
    },
    "documents": {"document-reading"},
    "internal_audits": {"planned-audit", "finding-response", "external-finding"},
    "training": {"training-renewal", "competency", "personnel-credential", "staff-declaration"},
    "labeval": {"software-review"},
    "management_reviews": {"management-action"},
}
# The admin role also does every operational role's work (accounts.roles.OPERATIONAL_ROLES).
SUPERVISORS = {"supervisor", "admin"}
CLIENT_ROLES = set(MANAGE_ROLES) | {"admin"}


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def switch_on(*keys):
    for key in keys:
        LabModule.objects.update_or_create(key=key, defaults={"is_enabled": True, "revision": 1})


def keys(response):
    return [row.row.key for row in response.context["queues"]]


def row(response, key):
    return next(item for item in response.context["queues"] if item.row.key == key)


def chunk(response, key):
    """The HTML of one row's link, its text without the tags."""
    html = response.content.decode()
    match = re.search(rf'<a[^>]*data-row="{key}"[^>]*>(.*?)</a>', html, re.DOTALL)
    assert match, f"row {key} is not drawn"
    return match.group(0), " ".join(re.sub(r"<[^>]+>", " ", match.group(1)).split())


@pytest.fixture
def organizations(db):
    """Two organizations waiting for a contact, one complete, one inactive, one only-inactive."""
    Client.objects.create(name="Example Bare Clinic", account_number="BARE")
    Client.objects.create(name="Example Second Clinic")
    done = Client.objects.create(name="Example Complete Clinic")
    ClientContact.objects.create(client=done, name="Pat Example", email="pat@example.invalid")
    Client.objects.create(name="Example Closed Clinic", is_active=False)
    former = Client.objects.create(name="Example Former Contact Clinic")
    ClientContact.objects.create(
        client=former, name="Former Contact", email="former@example.invalid", is_active=False
    )


@pytest.fixture
def quiet_laboratory(db):
    """Every organization has a contact: nothing on My work counts for a person with no tickets."""
    done = Client.objects.create(name="Example Complete Clinic")
    ClientContact.objects.create(client=done, name="Pat Example", email="pat@example.invalid")


# ---------------------------------------------------------------------------- the page


@pytest.mark.parametrize("role", ROLES)
def test_staff_landing_and_tabs_with_modules_off(client, staff, role):
    client.force_login(staff(f"land-{role}", role))
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    landing = "desk-oversight" if role in SUPERVISORS else "my-work"
    assert response.context["board"].key == landing
    expected = ["My work"]
    if role in SUPERVISORS:
        expected.append("Desk oversight")
    if role in {"account_manager", "admin"}:
        expected.append("Client accounts")
    if role == "admin":
        expected.append("Laboratory setup")
    tabs = response.context["tabs"]
    assert [tab["label"] for tab in tabs] == (expected if len(expected) > 1 else [])
    assert (b"vr-section-tabs" in response.content) == bool(tabs)
    if tabs:
        assert [tab["url"] for tab in tabs if tab["current"]] == [
            reverse("dashboard", query={"dashboard": landing})
        ]
    named = client.get(reverse("dashboard"), {"dashboard": "my-work"})
    assert named.status_code == 200
    assert named.context["board"].key == "my-work"
    assert "complaints-review" not in keys(named)
    if role in SUPERVISORS:
        assert "complaints-review" in keys(response)
    else:
        assert keys(named) == keys(response)


def test_an_unknown_dashboard_is_not_found(client, staff):
    client.force_login(staff("dash-unknown", "supervisor"))
    assert client.get(reverse("dashboard"), {"dashboard": "no-such-board"}).status_code == 404


def test_portal_accounts_are_redirected_to_their_home(client, client_org, portal_user):
    client.force_login(portal_user(client_org))
    response = client.get(reverse("dashboard"))
    assert response.status_code == 302 and response.url == reverse("portal:home")


def test_anonymous_visitors_are_sent_to_sign_in(client, db):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 302 and reverse("account_login") in response.url


def test_the_page_is_never_cached_and_shows_when_it_was_counted(client, staff):
    client.force_login(staff("dash-cache", "technical"))
    response = client.get(reverse("dashboard"))
    assert "no-store" in response["Cache-Control"] and "no-cache" in response["Cache-Control"]
    assert b"Counted at" in response.content
    assert response.context["counted_at"] is not None


# ---------------------------------------------------------------------------- who sees which row


@pytest.mark.parametrize("role", ROLES)
def test_rows_follow_the_account_s_roles_with_every_module_off(client, staff, role):
    client.force_login(staff(f"rows-{role}", role))
    response = client.get(reverse("dashboard"), {"dashboard": "my-work"})
    expected = set(EVERYONE)
    if role in CLIENT_ROLES:
        expected.add(NO_CONTACT)
    assert set(keys(response)) == expected, role
    assert len(keys(response)) == len(expected)


def test_approval_task_and_due_rows_require_a_human_staff_account(client, staff):
    automated = staff("automation", "admin")
    JobSettings.objects.create(rule_account=automated)
    client.force_login(automated)
    response = client.get(reverse("dashboard"), {"dashboard": "my-work"})
    assert response.status_code == 200
    assert not {"to-decide", "my-tasks", "due"} & set(keys(response))
    for route in ("approvals:todo", "ticket_tasks:mine", "due:work"):
        assert client.get(reverse(route)).status_code == 403
    oversight = client.get(reverse("dashboard"), {"dashboard": "desk-oversight"})
    assert oversight.status_code == 200
    assert 'aria-label="Overdue approvals and tasks by team"' not in oversight.text


@pytest.mark.parametrize("module", MODULE_WORK)
def test_due_row_keeps_the_same_link_as_available_work_changes(client, staff, module):
    client.force_login(staff("rows-module", "technical"))

    def work_types():
        board = client.get(reverse("dashboard"))
        assert set(keys(board)) == EVERYONE
        due = row(board, "due")
        assert due.count == 0 and due.url == reverse("due:work")
        form = client.get(due.url).context["filter_form"]
        return {key for key, _ in form.fields["kind"].choices if key}

    core = {"approval", "ticket-task", "certificate-end"}
    assert work_types() == core
    switch_on(module)
    assert work_types() == core | MODULE_WORK[module]
    LabModule.objects.filter(key=module).update(is_enabled=False)
    assert work_types() == core


def test_a_row_that_counts_nothing_shows_at_zero_without_a_warning_tone(
    client, staff, quiet_laboratory
):
    client.force_login(staff("dash-zero", "client_services"))
    response = client.get(reverse("dashboard"))
    assert row(response, NO_CONTACT).count == 0
    html, text = chunk(response, NO_CONTACT)
    assert 'data-tone="neutral"' in html and "0" in text.split()
    for item in response.context["queues"]:
        assert item.count == 0 and item.tone == "neutral"
        assert f'data-row="{item.row.key}"' in response.content.decode()


def test_the_empty_statement_shows_only_while_every_row_is_zero(client, staff, quiet_laboratory):
    client.force_login(staff("dash-empty", "client_services"))
    empty = client.get(reverse("dashboard"))
    assert empty.context["queues_clear"] is True
    assert STATEMENT in empty.content
    Client.objects.create(name="Example Bare Clinic")  # one row now counts something
    busy = client.get(reverse("dashboard"))
    assert busy.context["queues_clear"] is False
    assert row(busy, NO_CONTACT).count == 1
    assert (
        STATEMENT not in busy.content
    )  # the page help names the sentence; the status is not drawn


def test_count_matches_the_list_it_links_to(client, staff, organizations):
    client.force_login(staff("dash-manager", "account_manager"))
    response = client.get(reverse("dashboard"))
    item = row(response, NO_CONTACT)
    # Two without any contact, one whose only contact is inactive; inactive organizations out.
    assert item["count"] == 3
    assert item["url"] == f"{reverse('clients:client-list')}?active=yes&contacts=none"
    assert f'href="{item["url"].replace("&", "&amp;")}"'.encode() in response.content
    target = client.get(item["url"])
    assert target.status_code == 200
    assert target.context["page_obj"].paginator.count == item["count"]
    assert {c.name for c in target.context["page_obj"]} == {
        "Example Bare Clinic",
        "Example Second Clinic",
        "Example Former Contact Clinic",
    }
    assert item["tone"] == "warning" and item["area"] == "clients"
    assert item["oldest_at"] is None and item["status"] == "Incomplete"


def test_recently_added_organizations_is_gone_from_the_page(client, staff, organizations):
    client.force_login(staff("dash-recent", "account_manager"))
    response = client.get(reverse("dashboard"))
    # The page help says where they went; no panel, heading or region carries the name.
    assert not re.search(r">\s*Recently added organizations\s*<", response.content.decode())
    assert 'aria-label="Recently added organizations"' not in response.content.decode()
    assert "recent_clients" not in response.context
    assert b"Example Complete Clinic" not in response.content  # no organization is named


@pytest.mark.parametrize("role", ROLES)
def test_new_organization_stays_the_primary_action_for_those_who_add_them(client, staff, role):
    """Recently added organizations left the page; the action that adds one did not."""
    client.force_login(staff(f"new-{role}", role))
    html = client.get(reverse("dashboard"), {"dashboard": "my-work"}).content.decode()
    create = f'href="{reverse("clients:client-create")}"'
    assert (create in html) == (role in CLIENT_ROLES), role


def test_a_counted_row_reads_as_a_mapping(staff, organizations):
    reading = dashboards.read(staff("dash-map", "account_manager"), {})
    counted = dashboards.count_row(dashboards.NO_CONTACT, reading)
    assert counted["count"] == 3
    assert (
        counted["url"]
        == counted.url
        == dashboards.list_url("clients:client-list", {"active": "yes", "contacts": "none"})
    )
    with pytest.raises(KeyError):
        counted["no_such_name"]


# ---------------------------------------------------------------------------- each row on its own


def divide_by_zero(unassigned_only=True):
    """A stand-in for core.dashboards.list_rows whose queryset for the Unassigned row fails when
    it runs, in the database (a division by zero), not in Python."""
    real = dashboards.list_rows

    def failing(params, **query):
        rows = real(params, **query)
        if params.get("view") == "unassigned":
            rows = rows.extra(where=["1 / (%s) = 1"], params=[0])
        return rows

    return failing


@pytest.mark.django_db(transaction=True)
def test_a_row_whose_sql_fails_is_not_counted_and_the_rest_of_the_page_shows(
    client, staff, organizations, monkeypatch, caplog
):
    client.force_login(staff("dash-sql", "account_manager"))
    monkeypatch.setattr(dashboards, "list_rows", divide_by_zero())
    with caplog.at_level(logging.WARNING, logger="core.dashboards"):
        response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    failed = row(response, "unassigned")
    assert failed.count is None and failed.failed
    html, text = chunk(response, "unassigned")
    assert "Could not be counted" in text
    assert not re.search(r"\d", text)  # no number, not even a zero
    # The rows counted before and after it still have their figures: its savepoint was rolled
    # back and the page's reading went on.
    assert row(response, "my-open").count == 0
    assert row(response, NO_CONTACT).count == 3
    assert [item.row.key for item in response.context["queues"] if item.failed] == ["unassigned"]
    records = [r for r in caplog.records if r.name == "core.dashboards"]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "unassigned" in message and "DataError" in message
    assert "division by zero" not in message and "zero" not in message.lower()
    assert records[0].exc_info is None  # nothing of the exception's own text is kept


def test_a_row_that_raises_in_python_is_not_counted_and_the_log_keeps_only_its_class(
    client, staff, organizations, monkeypatch, caplog
):
    real = dashboards.list_rows

    def raising(params, **query):
        if params.get("view") == "unassigned":
            raise RuntimeError("secret value Example Patient")
        return real(params, **query)

    client.force_login(staff("dash-python", "account_manager"))
    monkeypatch.setattr(dashboards, "list_rows", raising)
    with caplog.at_level(logging.WARNING, logger="core.dashboards"):
        response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    assert row(response, "unassigned").count is None
    assert "Could not be counted" in chunk(response, "unassigned")[1]
    assert row(response, NO_CONTACT).count == 3
    [record] = [r for r in caplog.records if r.name == "core.dashboards"]
    assert "unassigned" in record.getMessage() and "RuntimeError" in record.getMessage()
    assert "secret" not in record.getMessage() and "Patient" not in record.getMessage()
    assert "secret" not in response.content.decode()
