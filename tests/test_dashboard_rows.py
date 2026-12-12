"""Every row every dashboard declares (core.dashboards.DASHBOARDS), walked against the
demonstration: for each demonstration staff account a row is shown to, its figure equals the count
of the list page it links to, and so does each part that links to a list. The loop reads the
declarations, so a row added later is checked without changing the test. Also: each My work row
counts something for the accounts that do that work (the demonstration seed's job), a row is
counted with one aggregate query, and the page's query count is fixed whatever the amount of data.
"""

from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from clients.models import Client
from core import dashboards
from core.models import LabModule
from core.modules import MODULES
from tests.test_demo_seed import SHARED

pytestmark = pytest.mark.django_db

ACCOUNTS = (
    "demo_admin",
    "demo_supervisor",
    "demo_client_services",
    "demo_technical",
    "demo_account_manager",
)
WORKERS = ("demo_client_services", "demo_technical", "demo_account_manager")


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def demonstration(monkeypatch):
    """The demonstration seed, with every optional module on (the seed switches on those it
    fills; any it leaves off is switched on here)."""
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0, stdout=StringIO())
    for key in MODULES:
        LabModule.objects.update_or_create(key=key, defaults={"is_enabled": True})
    return {name: User.objects.get(username=name) for name in ACCOUNTS}


def reading_for(user):
    return dashboards.read(user, {key: True for key in MODULES})


def declared():
    """(board, row) for every row of every declared dashboard."""
    return [(board, row) for board in dashboards.DASHBOARDS for row in board.rows()]


def pages_count(browser, url):
    response = browser.get(url)
    assert response.status_code == 200, f"{url} answered {response.status_code}"
    if "page_obj" in response.context:
        return response.context["page_obj"].paginator.count
    return response.context["total"]


def test_every_declared_row_counts_what_its_list_shows(client, demonstration):
    visited, wrong = set(), []
    for name, user in demonstration.items():
        client.force_login(user)
        reading = reading_for(user)
        for board in dashboards.visible(reading):
            shown = [row for row in board.rows() if row.shown_to(reading)]
            page = client.get(reverse("dashboard"), {"dashboard": board.key})
            assert page.status_code == 200, f"{board.key} answered {page.status_code} for {name}"
            assert [item.row.key for item in page.context["queues"]] == [r.key for r in shown], (
                f"dashboard {board.key} draws other rows than it declares for {name}"
            )
            for row in shown:
                where = f"dashboard {board.key}, row {row.key}, account {name}"
                counted = dashboards.count_row(row, reading)
                visited.add((board.key, row.key))
                if counted.failed:
                    wrong.append(f"{where}: could not be counted")
                    continue
                listed = pages_count(client, counted.url)
                if counted.count != listed:
                    wrong.append(f"{where}: dashboard {counted.count}, list {listed}")
                for part in counted.parts:
                    if part["url"]:
                        listed = pages_count(client, part["url"])
                        if part["count"] != listed:
                            wrong.append(
                                f"{where}, part {part['key']}: dashboard {part['count']}, "
                                f"list {listed}"
                            )
    assert not wrong, "\n".join(wrong)
    expected = {(board.key, row.key) for board, row in declared()}
    assert visited == expected, f"never counted for any demonstration account: {expected - visited}"


def test_each_my_work_row_counts_something_for_the_accounts_that_do_that_work(demonstration):
    """Every declared row counts something in the demonstration: for at least one of the three
    accounts that land on My work where any of them sees the row, and for the supervisor account
    where only supervisors see it (docs/product.md, "Dashboards")."""
    readings = {name: reading_for(user) for name, user in demonstration.items()}
    empty = []
    for row in dashboards.MY_WORK.rows():
        shown_to = [name for name in WORKERS if row.shown_to(readings[name])] or [
            name for name in ACCOUNTS if row.shown_to(readings[name])
        ]
        if not shown_to:
            empty.append(f"{row.key}: shown to no demonstration account")
            continue
        figures = {name: dashboards.count_row(row, readings[name]).count for name in shown_to}
        if not any(figures.values()):
            empty.append(f"{row.key}: {figures}")
    assert not empty, "My work rows at zero for every account that sees them:\n" + "\n".join(empty)


# What a list's scope helpers read before its query is built, as its own page does: the account's
# roles (accounts.roles.effective_roles) and, for an optional module's list, the module's switch.
# They do not depend on how many records there are.
SCOPE_LOOKUPS = ('SELECT "auth_group"."name"', 'SELECT 1 AS "a" FROM "core_labmodule"')
# Records review checks explicit permission in the list selector, even after the tab check.
REVIEW_LOOKUPS = (
    '(SELECT "auth_group"."name" AS "name",',  # roles_and_capabilities
    'SELECT 1 AS "a" FROM "accounts_user_user_permissions"',
    'SELECT 1 AS "a" FROM "auth_group"',
)
MOST_SCOPE_LOOKUPS = 4


def test_each_row_is_counted_with_one_aggregate_query(demonstration):
    """A row's count, its parts and its oldest come from one aggregate statement over the rows
    its list shows: nothing is read for each record or for each part. The only other statements
    are the scope helpers' own reads of the account's roles and of the module's switch."""
    readings = {name: reading_for(user) for name, user in demonstration.items()}
    wrong = []
    for board, row in declared():
        name = next(
            n
            for n, reading in readings.items()
            if board.shown_to(reading) and row.shown_to(reading)
        )
        with CaptureQueriesContext(connection) as captured:
            counted = dashboards.count_row(row, readings[name])
        statements = [
            query["sql"]
            for query in captured.captured_queries
            if "SAVEPOINT" not in query["sql"].upper()
        ]
        where = f"dashboard {board.key}, row {row.key}, account {name}"
        if counted.failed:
            wrong.append(f"{where}: could not be counted")
            continue
        scope = SCOPE_LOOKUPS
        if board.key == "records-review":
            scope += REVIEW_LOOKUPS
        if row.key == "unused-accounts":
            scope += ('SELECT "audit_review_unusedperiod"."id"',)
        if row.key in {"approve-documents", "due"}:
            # The document selectors check whether a reviewer must be independent.
            scope += ('SELECT "core_signingpolicy"."id"',)
        lookups = [sql for sql in statements if sql.lstrip().startswith(scope)]
        counting = [sql for sql in statements if sql not in lookups]
        prefix = "SELECT COUNT(DISTINCT"
        if row.key == "due":
            prefix = 'SELECT COUNT(*), COUNT("IDENTITY") FILTER (WHERE "LATE"), MIN("DEADLINE")'
        if len(counting) != 1 or not counting[0].lstrip().upper().startswith(prefix):
            shown = [statement[:90] for statement in counting]
            wrong.append(f"{where}: {len(counting)} statements besides the scope reads: {shown}")
        if len(lookups) > MOST_SCOPE_LOOKUPS:
            wrong.append(f"{where}: {len(lookups)} reads of roles and switches")
    assert not wrong, "\n".join(wrong)


# The page's queries, for My work with every module on and every row shown (admin holds the other
# roles' rows), after a warm-up request. The page's own fixed work includes the session,
# the account and its roles, whether the account is automated, the module switches, the settings,
# the laboratory, the announcements and the menu. Each of the 9 rows adds a savepoint and its
# release, its aggregate query and the scope reads that its list uses.
# The same page with more data must run exactly as many queries as with little (below).
PAGE_QUERY_BOUND = 63


def row_url(response, key):
    return next(item.url for item in response.context["queues"] if item.row.key == key)


def make_tickets(actor, how_many):
    from desk import services
    from desk.models import EntryKind
    from taxonomy.models import RequestCategory
    from teams.models import TeamMembership, ensure_default_team

    team = ensure_default_team()
    TeamMembership.objects.get_or_create(team=team, user=actor)
    group = RequestCategory.objects.create(key="status-and-results", name="Status and results")
    category = RequestCategory.objects.create(
        key="missing-result", name="Missing result or report", parent=group, client_may_raise=True
    )
    for number in range(how_many):
        services.create_request(
            actor=actor,
            category=category,
            subject=f"Example ticket {number:03}",
            first_entry_kind=EntryKind.NOTE,
            first_entry_body="Example note.",
            channel="phone",
        )


@pytest.mark.parametrize("regional", [False, True])
def test_the_page_runs_a_fixed_number_of_queries_whatever_the_amount_of_data(
    client, staff, django_assert_max_num_queries, regional, request
):
    for key in MODULES:
        LabModule.objects.create(key=key, is_enabled=True, revision=1)
    manager = staff("dash-bound", "admin")
    if regional:
        from region_access.models import RegionGrant, RegionPolicy
        from teams.models import TeamMembership

        network = request.getfixturevalue("regional_network")
        TeamMembership.objects.create(user=manager, team=network.teams["MAIN"])
        RegionGrant.objects.create(
            user=manager, region=network.regions["NORTH"], granted_by=network.admin
        )
        RegionPolicy.objects.create(is_enabled=True)
        Client.objects.create(name="Out of scope", country="AU")
    client.force_login(manager)
    url = reverse("dashboard", query={"dashboard": "my-work"})
    client.get(url)  # warm content-type and permission caches
    with CaptureQueriesContext(connection) as little:
        small = client.get(url)
    assert small.status_code == 200 and len(small.context["queues"]) == 9

    # More than one page (25) of organizations and of tickets, and every row counting.
    Client.objects.bulk_create(
        Client(name=f"Example Clinic {n:03}", country="CA") for n in range(60)
    )
    make_tickets(manager, 30)
    # Multiple laboratories also resolve the reader's automatic time zone.
    with django_assert_max_num_queries(PAGE_QUERY_BOUND + int(regional)):
        response = client.get(url)
    assert response.status_code == 200
    counts = {item.row.key: item.count for item in response.context["queues"]}
    assert counts["no-contact"] == 60  # one aggregate counts every record, not just a page
    unassigned = client.get(row_url(response, "unassigned"))
    assert counts["unassigned"] == unassigned.context["page_obj"].paginator.count
    assert counts["unassigned"] > 25  # more than one page of the list it counts
    with CaptureQueriesContext(connection) as many:
        client.get(url)
    assert len(many) == len(little), "the page's queries grow with its data"
