"""Deployment, rollback and the demonstration's My work pages."""

import json
import os
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

BASE = "bc85b76"
ROOT = Path(__file__).resolve().parents[1]
WORKERS = ("demo_client_services", "demo_technical", "demo_account_manager")
RESET_TIME = datetime(2026, 12, 9, 8, tzinfo=UTC)


@pytest.mark.django_db(transaction=True)
def test_settings_migration_round_trip_preserves_an_empty_laboratory():
    from core.dashboard_settings import current
    from core.demo import nonempty_tables
    from core.models import DashboardSettings

    previous = [("core", "0012_signoff_and_director")]
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    table = DashboardSettings._meta.db_table
    try:
        MigrationExecutor(connection).migrate(previous)
        before = set(connection.introspection.table_names())
        assert table not in before
        assert nonempty_tables() == []

        MigrationExecutor(connection).migrate([("core", "0014_dashboard_complaint_days")])
        assert set(connection.introspection.table_names()) == before | {table}
        assert (current().waiting_on_client_days, current().complaint_days, current().revision) == (
            7,
            5,
            0,
        )
        assert nonempty_tables() == []

        MigrationExecutor(connection).migrate(previous)
        assert set(connection.introspection.table_names()) == before
        assert nonempty_tables() == []
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db(transaction=True)
def test_schema_rollback_preserves_the_prior_directory_and_settings_audit(staff, client_org):
    from core.dashboard_settings import ACTION, save_settings
    from core.models import AuditEvent, DashboardSettings

    actor = staff("rollout-administrator", "admin")
    save_settings(
        actor=actor,
        waiting_on_client_days=13,
        expected_revision=0,
        reason="Synthetic calendar change",
    )
    recorded = AuditEvent.objects.values().get(action=ACTION)
    org = type(client_org).objects.values().get(pk=client_org.pk)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("core", "0012_signoff_and_director")])
        assert DashboardSettings._meta.db_table not in connection.introspection.table_names()
        assert AuditEvent.objects.values().get(action=ACTION) == recorded
        assert type(client_org).objects.values().get(pk=client_org.pk) == org
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert not DashboardSettings.objects.exists()
    assert AuditEvent.objects.values().get(action=ACTION) == recorded
    assert type(client_org).objects.values().get(pk=client_org.pk) == org


@pytest.fixture
def seed(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "shared synthetic demonstration passphrase")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "separate synthetic administrator passphrase")

    def run():
        with patch("django.utils.timezone.now", return_value=RESET_TIME):
            call_command("seed_demo", verbosity=0, stdout=StringIO())

    return run


def dashboard_rows(client, name):
    from accounts.models import User

    client.force_login(User.objects.get(username=name))
    with patch("django.utils.timezone.now", return_value=RESET_TIME):
        response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    rows = response.context["queues"]
    assert all(row.count is not None for row in rows)
    return rows


@pytest.mark.django_db
def test_each_declared_row_has_work_for_one_of_the_three_named_demo_accounts(client, seed):
    """Adapted to the round's resolution: the documentation now says each row the three accounts
    see counts for at least one of them, and Complaints awaiting my review, which only
    supervisors see, for the supervisor account (docs/product.md, "Dashboards")."""
    from core.dashboards import MY_WORK

    seed()
    visible_work = {
        row.row.key for name in WORKERS for row in dashboard_rows(client, name) if row.count > 0
    }
    supervisor_work = {
        row.row.key for row in dashboard_rows(client, "demo_supervisor") if row.count > 0
    }
    unrepresented = {row.key for row in MY_WORK.rows()} - visible_work
    assert not unrepresented, f"No positive row on any of the three dashboards: {unrepresented}"
    assert "complaints-review" in supervisor_work


@pytest.mark.django_db
def test_repeat_seed_preserves_the_work_created_in_an_empty_laboratory(seed, client):
    from core.demo import nonempty_tables
    from core.models import DashboardSettings
    from desk.models import RequestEntry, ServiceRequest
    from internal_audits.models import Finding

    assert nonempty_tables() == []
    seed()

    def snapshot():
        return (
            list(ServiceRequest.objects.order_by("pk").values_list("pk", "status", "assignee_id")),
            list(RequestEntry.objects.order_by("pk").values_list("pk", "kind", "created_at")),
            list(Finding.objects.order_by("pk").values_list("pk", "respond_by", "closed_at")),
            {
                name: [
                    (row.row.key, row.count, row.oldest_at) for row in dashboard_rows(client, name)
                ]
                for name in WORKERS
            },
        )

    first = snapshot()
    assert all(first)
    seed()
    assert snapshot() == first
    assert not DashboardSettings.objects.exists()


def exercise_previous_worker(database_name, row_urls):
    """Invoked in a fresh Python interpreter with the base commit as the working directory."""
    import django
    from django.conf import settings
    from django.test import Client
    from django.test.utils import setup_test_environment

    assert database_name.startswith("test_")
    settings.DATABASES["default"]["NAME"] = database_name
    django.setup()

    from accounts.models import User

    assert Path(settings.BASE_DIR) == Path.cwd()
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        assert cursor.fetchone() == (database_name,)
    assert "core_dashboardsettings" in connection.introspection.table_names()
    call_command("collectstatic", interactive=False, verbosity=0)
    setup_test_environment()
    client = Client()
    client.force_login(User.objects.get(username="demo_client_services"))
    dashboard = client.get(reverse("dashboard"), {"dashboard": "my-work"})
    assert dashboard.status_code == 200
    assert b"Recently added organizations" in dashboard.content
    assert b"Overdue tickets" in dashboard.content

    def ticket_ids(url, params=None):
        listing = client.get(url, params)
        assert listing.status_code == 200
        assert listing.context["filter_form"].is_valid()
        return {row.pk for row in listing.context["page_obj"].paginator.object_list}

    # New parameter names are ignored. The previously supported view and status still apply.
    for row_key, unknown in (
        ("waiting-for-answer", "answer"),
        ("waiting-on-client", "waiting_before"),
    ):
        link = urlsplit(row_urls[row_key])
        known = {key: values[0] for key, values in parse_qs(link.query).items() if key != unknown}
        expected = ticket_ids(link.path, known)
        assert expected
        assert ticket_ids(row_urls[row_key]) == expected

    # An older worker cannot serve Due. Keep checking the original finding filter as well.
    assert client.get(row_urls["due"]).status_code == 404
    row_urls["findings-overdue"] = reverse(
        "internal_audits:finding-list", query={"show": "mine-overdue"}
    )
    # New values for previously known choice fields give the normal invalid-filter response.
    for row_key, field in (("complaints-undecided", "complaint"), ("findings-overdue", "show")):
        listing = client.get(row_urls[row_key])
        assert listing.status_code == 200
        assert field in listing.context["filter_form"].errors
        assert listing.context["page_obj"].paginator.count == 0


@pytest.mark.django_db(transaction=True)
def test_previous_release_serves_its_dashboard_and_the_new_workers_links(tmp_path, seed, client):
    from accounts.models import User
    from core.dashboard_settings import save_settings

    # Adopted: the base commit is absent from a shallow clone (as in CI); skip there.
    present = subprocess.run(
        ["git", "cat-file", "-e", f"{BASE}^{{commit}}"], cwd=ROOT, capture_output=True
    )
    if present.returncode != 0:
        pytest.skip(f"The release before ({BASE}) is not in this clone's history.")
    seed()
    save_settings(
        actor=User.objects.get(username="demo_admin"),
        waiting_on_client_days=9,
        expected_revision=0,
        reason="Synthetic rollout check",
    )
    row_urls = {row.row.key: row.url for row in dashboard_rows(client, "demo_client_services")}

    old = tmp_path / "previous-release"
    old.mkdir()
    archive = tmp_path / "previous-release.tar"
    subprocess.run(["git", "archive", "-o", str(archive), BASE], cwd=ROOT, check=True)
    with tarfile.open(archive) as source:
        source.extractall(old, filter="data")

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json, runpy, sys\n"
            "worker = runpy.run_path(sys.argv[1])['exercise_previous_worker']\n"
            "worker(sys.argv[2], json.loads(sys.argv[3]))",
            str(Path(__file__).resolve()),
            connection.settings_dict["NAME"],
            json.dumps(row_urls),
        ],
        cwd=old,
        env={**os.environ, "PYTHONPATH": str(old), "DJANGO_SETTINGS_MODULE": "config.settings"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
