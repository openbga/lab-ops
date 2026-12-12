"""Installation, reversal and adjacent states of the four history guards added in round 2."""

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from psycopg import sql

from core.models import AuditEvent
from internal_audits import services
from internal_audits.models import Audit, AuditSettings, ChecklistQuestion
from internal_audits.tests.conftest import go, prepare_and_sign

pytestmark = pytest.mark.django_db

NEW_TRIGGERS = {
    "internal_audit_auditor_insert",
    "internal_audit_question_insert",
    "internal_audit_finding_insert",
    "internal_audit_settings_guard",
}
NEW_FUNCTIONS = {"internal_audits_insert_guard", "internal_audits_settings_guard"}


def installed_guards():
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT t.tgname FROM pg_trigger t
            JOIN pg_class c ON c.oid = t.tgrelid
            WHERE c.relnamespace = current_schema()::regnamespace
              AND t.tgenabled IN ('O','A') AND NOT t.tgisinternal AND t.tgname = ANY(%s)
            """,
            [list(NEW_TRIGGERS)],
        )
        triggers = {name for (name,) in cursor.fetchall()}
        cursor.execute(
            """
            SELECT proname FROM pg_proc WHERE pronamespace = current_schema()::regnamespace
              AND proname = ANY(%s)
            """,
            [list(NEW_FUNCTIONS)],
        )
        return triggers, {name for (name,) in cursor.fetchall()}


@pytest.mark.django_db(transaction=True)
def test_reversing_and_reapplying_an_empty_module_replaces_all_new_guards():
    assert not Audit.objects.exists()
    assert installed_guards() == (NEW_TRIGGERS, NEW_FUNCTIONS)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("internal_audits", None)])
        assert installed_guards() == (set(), set())
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert installed_guards() == (NEW_TRIGGERS, NEW_FUNCTIONS)


def test_a_failed_first_save_rolls_back_the_protected_settings_row(modules_on, sup):
    assert services.current_settings().revision == 0
    with pytest.raises(ValidationError, match="listed twice"):
        services.save_settings(
            actor=sup, expected_revision=0, action_classes="Local\nLOCAL", other_classes=""
        )
    assert not AuditSettings.objects.exists()
    assert not AuditEvent.objects.filter(action="internal_audit.classes_saved").exists()
    row = services.save_settings(
        actor=sup, expected_revision=0, action_classes="Local", other_classes=""
    )
    assert row.revision == 1
    assert AuditEvent.objects.filter(action="internal_audit.classes_saved").count() == 1


def attach_guard(cursor, trigger, sample, event):
    """Attach the installed function to a temporary sample with the input columns it reads."""
    cursor.execute(
        """
        SELECT p.pronamespace::regnamespace::text, p.proname FROM pg_trigger t
        JOIN pg_proc p ON p.oid = t.tgfoid
        WHERE t.tgname = %s AND p.pronamespace = current_schema()::regnamespace
          AND NOT t.tgisinternal
        """,
        [trigger],
    )
    (function,) = cursor.fetchall()
    cursor.execute(
        sql.SQL(
            "CREATE TRIGGER sample_guard BEFORE {} ON {} FOR EACH ROW EXECUTE FUNCTION {}()"
        ).format(sql.SQL(event), sql.Identifier(sample), sql.Identifier(*function))
    )


def test_the_new_settings_guard_preserves_classes_in_a_row_copy(modules_on, sup):
    row = services.save_settings(
        actor=sup, expected_revision=0, action_classes="Review", other_classes="Observe"
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TEMP TABLE sample_class_lists ON COMMIT DROP AS SELECT * "
            "FROM internal_audits_auditsettings WHERE id = %s",
            [row.pk],
        )
        attach_guard(cursor, "internal_audit_settings_guard", "sample_class_lists", "DELETE")
        with pytest.raises(DatabaseError, match="finding classes cannot be deleted") as error:
            with transaction.atomic():
                cursor.execute("DELETE FROM pg_temp.sample_class_lists")
        assert error.value.__cause__.sqlstate == "P0001"
        cursor.execute("SELECT id, revision FROM pg_temp.sample_class_lists")
        assert cursor.fetchall() == [(row.pk, row.revision)]


def test_closed_audit_guard_does_not_freeze_another_audits_checklist(make_audit, sup):
    finished = make_audit()
    ongoing = make_audit()
    go(
        services.state_independence,
        sup,
        finished,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, finished, reason="The audit team is ready to begin.")
    prepare_and_sign(sup, finished, summary="Reviewed.")
    go(
        services.acknowledge,
        finished.manager,
        finished,
        reason="I have reviewed the approved report.",
    )
    go(
        services.add_questions,
        sup,
        ongoing,
        questions="Was the handover checked?",
        reason="Cover the planned checks.",
    )
    assert ChecklistQuestion.objects.filter(audit=ongoing).count() == 1
    with connection.cursor() as cursor:
        cursor.execute("CREATE TEMP TABLE sample_question (audit_id bigint) ON COMMIT DROP")
        attach_guard(cursor, "internal_audit_question_insert", "sample_question", "INSERT")
        with pytest.raises(DatabaseError, match="reported internal audit takes no new") as error:
            with transaction.atomic():
                cursor.execute("INSERT INTO pg_temp.sample_question VALUES (%s)", [finished.pk])
        assert error.value.__cause__.sqlstate == "P0001"


@pytest.mark.django_db(transaction=True)
def test_insert_guard_holds_the_parent_while_accepting_an_open_audit(make_audit):
    """Observe only locks acquired by the guard of a permitted sample row, without signing."""
    audit = make_audit()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE TEMP TABLE sample_question (audit_id bigint) ON COMMIT DROP")
        attach_guard(cursor, "internal_audit_question_insert", "sample_question", "INSERT")
        cursor.execute("INSERT INTO pg_temp.sample_question VALUES (%s)", [audit.pk])
        cursor.execute(
            """
            SELECT mode FROM pg_locks WHERE pid = pg_backend_pid() AND granted
              AND relation = 'internal_audits_audit'::regclass
            """
        )
        modes = {mode for (mode,) in cursor.fetchall()}
    # Any row-locking read (including the service's SELECT FOR UPDATE) also holds at least
    # RowShareLock on the table. An exclusive table lock could serialize the decision too.
    assert modes - {"AccessShareLock"}, f"Parent lock modes during accepted insert: {sorted(modes)}"
