"""History protection checks against the migrated schema. Test DDL rolls back with each test."""

import io

import pytest
from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.urls import reverse

from core import history_integrity as integrity
from core.models import LabModule
from region_access.models import RegionPolicy

pytestmark = pytest.mark.django_db


def test_inventory_covers_the_migrated_history_guards():
    # New triggers on application tables need a decision here. The two exclusions check
    # client account kind and approval form compatibility, independent of stored history.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.relname, t.tgname
              FROM pg_catalog.pg_trigger t
              JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
             WHERE NOT t.tgisinternal AND pg_catalog.pg_table_is_visible(c.oid)
               AND c.relname = ANY(%s)
            """,
            [[model._meta.db_table for model in apps.get_models(include_auto_created=True)]],
        )
        guards = set(cursor) - {
            ("accounts_user", "clients_account_kind_is_permanent"),
            ("approvals_step", "approval_step_table"),
        }
    expected = set(integrity.TRIGGERS)
    if apps.is_installed("inbound"):
        expected.update(integrity.INBOUND_TRIGGERS)
    assert guards == expected
    result = integrity.check_history()
    assert result.passed, result.problems
    assert result.expected == len(guards)


def test_command_accepts_always_enabled_and_only_reads_catalogue(django_assert_num_queries):
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE core_signoff ENABLE ALWAYS TRIGGER sign_off_immutable")
    out = io.StringIO()
    with django_assert_num_queries(3) as queries:
        call_command("check_history", stdout=out)
    assert "expected history triggers are present and enabled" in out.getvalue()
    assert [q["sql"].split()[0] for q in queries] == ["SAVEPOINT", "SELECT", "RELEASE"]
    assert "pg_catalog.pg_trigger" in queries[1]["sql"]


def test_command_reports_every_problem_including_disabled_modules():
    LabModule.objects.create(key="documents", is_enabled=False)
    with connection.cursor() as cursor:
        cursor.execute("DROP TRIGGER record_revision_immutable ON core_recordrevision")
        cursor.execute("ALTER TABLE documents_version DISABLE TRIGGER document_version_guard")
        cursor.execute(
            "ALTER TABLE request_forms_fieldvalue ENABLE REPLICA TRIGGER "
            "request_forms_value_immutable"
        )
        # A trigger of the same name on another table is immaterial.
        cursor.execute(
            "CREATE TRIGGER record_revision_immutable BEFORE UPDATE OR DELETE ON core_signoff "
            "FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation()"
        )
    errors = io.StringIO()
    with pytest.raises(CommandError, match="History trigger check failed"):
        call_command("check_history", stderr=errors)
    assert errors.getvalue().splitlines() == [
        "Missing: record_revision_immutable on core_recordrevision.",
        "Disabled for application writes: document_version_guard on documents_version.",
        "Disabled for application writes: request_forms_value_immutable "
        "on request_forms_fieldvalue.",
    ]
    assert len(integrity.check_history().problems) == 3  # No repair.


def test_guard_must_cover_expected_events_on_the_table_used_by_django():
    with connection.cursor() as cursor:
        # The real table still has a healthy trigger of the same name.
        cursor.execute("CREATE TEMP TABLE core_auditevent (id bigint)")
        cursor.execute(
            "CREATE TRIGGER audit_immutable BEFORE DELETE ON core_auditevent "
            "FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation()"
        )
    result = integrity.check_history()
    assert not result.passed
    assert result.problems == (
        ("core_auditevent", "audit_immutable", "Unexpected trigger events or timing"),
    )


def test_security_settings_reports_live_schema_without_reading_regional_records(client, staff):
    admin = staff("history_admin", "admin")
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(admin)
    url = reverse("security-settings")
    page = client.get(url)
    assert page.status_code == 200
    assert b'href="#history-integrity-heading"' in page.content
    assert b"expected history triggers are present and enabled" in page.content

    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE core_recordrevision DISABLE TRIGGER record_revision_immutable")
    page = client.get(url)
    assert page.status_code == 200
    assert b"History protection incomplete" in page.content
    assert b"record_revision_immutable" in page.content
    assert b"expected history triggers are present and enabled" not in page.content


def test_history_protection_is_for_administrators_only(client, staff):
    supervisor = staff("history_supervisor", "supervisor")
    with pytest.raises(PermissionDenied):
        integrity.history_integrity_status(supervisor)
    client.force_login(supervisor)
    assert client.get(reverse("security-settings")).status_code == 403


def test_catalogue_error_marks_check_unavailable_without_aborting_page(client, staff, monkeypatch):
    def fail(expected):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / 0")

    monkeypatch.setattr(integrity, "_installed", fail)
    with pytest.raises(CommandError, match="Could not read the PostgreSQL history triggers"):
        call_command("check_history")
    client.force_login(staff("history_admin", "admin"))
    page = client.get(reverse("security-settings"))
    assert page.status_code == 200
    assert b"Check unavailable" in page.content
    assert b"division by zero" not in page.content
    assert b"expected history triggers are present and enabled" not in page.content
