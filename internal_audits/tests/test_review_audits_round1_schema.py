"""History guarantees of the migrated schema and an ordinary audit's signed follow-up."""

import pytest
from django.db import connection

from core import signoffs
from core.models import SignOff
from internal_audits import services
from internal_audits.models import (
    Audit,
    AuditAuditor,
    AuditSettings,
    AuditStatus,
    ChecklistQuestion,
    Finding,
    FindingLink,
)
from internal_audits.tests.conftest import go, prepare_and_sign

pytestmark = pytest.mark.django_db


def guarded_tables(event):
    """Tables with a user trigger enabled for this event in the application's schema."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT DISTINCT trigger_info.event_object_table
            FROM information_schema.triggers AS trigger_info
            JOIN pg_class AS rel
              ON rel.oid = to_regclass(format('%%I.%%I', trigger_info.event_object_schema,
                                              trigger_info.event_object_table))
            JOIN pg_trigger AS trig
              ON trig.tgrelid = rel.oid AND trig.tgname = trigger_info.trigger_name
            WHERE trigger_info.event_object_schema = current_schema()
              AND trigger_info.event_manipulation = %s
              AND NOT trig.tgisinternal AND trig.tgenabled IN ('O', 'A')
            """,
            [event],
        )
        return {name for (name,) in cursor.fetchall()}


RECORD_TABLES = {
    model._meta.db_table for model in (Audit, AuditAuditor, ChecklistQuestion, Finding, FindingLink)
}


@pytest.mark.parametrize("event", ["UPDATE", "DELETE"])
def test_audit_records_have_database_history_guards(event):
    assert not (RECORD_TABLES - guarded_tables(event))


def test_finding_class_settings_have_the_documented_deletion_guard():
    assert AuditSettings._meta.db_table in guarded_tables("DELETE"), (
        "Finding class settings have no deletion trigger"
    )


def test_every_collection_frozen_at_reporting_has_an_insert_guard():
    frozen = {model._meta.db_table for model in (AuditAuditor, ChecklistQuestion, Finding)}
    missing = sorted(frozen - guarded_tables("INSERT"))
    assert not missing, f"Reported-audit collections without an insert trigger: {missing}"


def report_rows(audit):
    """All stored columns, except the fields changed by acknowledgement and follow-up."""
    audit_row = Audit.objects.values().get(pk=audit.pk)
    for name in (
        "updated_at",
        "status",
        "manager_id",
        "revision",
        "acknowledged_at",
        "acknowledgement_sign_off_id",
        "closed_at",
    ):
        del audit_row[name]
    findings = list(Finding.objects.filter(audit=audit).order_by("pk").values())
    for row in findings:
        for name in ("closed_at", "closed_by_id", "closure_note"):
            del row[name]
    return (
        audit_row,
        list(AuditAuditor.objects.filter(audit=audit).order_by("pk").values()),
        list(ChecklistQuestion.objects.filter(audit=audit).order_by("pk").values()),
        findings,
    )


def test_follow_up_keeps_every_reported_value(make_audit, sup, aud, manager, tech):
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="", other_classes="Observation"
    )
    audit = make_audit(auditors=[aud])
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    checked, removed = go(
        services.add_questions,
        sup,
        audit,
        questions="Check A?\nCheck B?",
        reason="Cover the planned checks.",
    )
    go(services.remove_question, sup, audit, question=removed, reason="Outside the revised scope.")
    go(
        services.answer_question,
        aud,
        audit,
        question=checked,
        answer="observation",
        note="Seen.",
        reason="Record the outcome of the inspection.",
    )
    details = {
        "finding_class": "Observation",
        "requirement": "Local clause A",
        "evidence": "Synthetic checklist record A",
        "question": checked,
    }
    finding = go(
        services.record_finding,
        aud,
        audit,
        statement="Observation A",
        **details,
        reason="Document the inspection evidence.",
    )
    withdrawn = go(
        services.record_finding,
        aud,
        audit,
        statement="Duplicate A",
        **details,
        reason="Document the inspection evidence.",
    )
    go(services.withdraw_finding, aud, audit, finding=withdrawn, reason="Already recorded.")
    signed = prepare_and_sign(sup, audit, summary="One observation.")
    old_rows = report_rows(signed)
    signature = SignOff.objects.get(pk=signed.report_sign_off_id)
    old_content = signature.content

    go(services.change_manager, sup, audit, manager=tech, reason="New team manager.")
    go(
        services.open_capa,
        sup,
        audit,
        finding=finding,
        title="Check A",
        problem="Review A.",
        reason="Plan corrective action.",
    )
    link = FindingLink.objects.get(finding=finding)
    go(services.unlink_record, tech, audit, link=link, reason="Follow-up complete.")
    go(services.acknowledge, tech, audit, reason="I have reviewed the approved report.")
    go(
        services.close_finding,
        aud,
        audit,
        finding=finding,
        note="Verified by examination.",
        reason="The correction has been checked.",
    )

    audit.refresh_from_db()
    assert audit.status == AuditStatus.CLOSED
    assert audit.manager_id == tech.pk
    assert SignOff.objects.get(pk=audit.acknowledgement_sign_off_id).signed_by_id == tech.pk
    signature.refresh_from_db()
    assert signature.content == old_content
    assert signoffs.intact(signature)
    assert signoffs.signed(signature)["record"]["audit"]["manager"]["id"] == manager.pk
    assert report_rows(audit) == old_rows
    link.refresh_from_db()
    assert link.removed_by_id == tech.pk and link.removal_reason == "Follow-up complete."


def test_installed_row_guards_reject_sql_changes_to_frozen_business_fields(
    make_audit, sup, manager
):
    """Exercise the deployed functions on temporary row copies so only the guard can refuse.

    A real reported parent supplies the state read by the child guards. The copies have
    no type-independent checks, foreign keys or uniqueness constraints to mask a guard.
    """
    from django.db import DatabaseError, transaction
    from django.utils import timezone
    from psycopg import sql

    from internal_audits.tests.test_pages import record
    from locations.models import PerformingLaboratory

    laboratory = PerformingLaboratory.objects.create(code="SYN", name="Example laboratory")
    audit = make_audit(laboratory=laboratory)
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="", other_classes="Observation"
    )
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    (question,) = go(
        services.add_questions,
        sup,
        audit,
        questions="Was the handover recorded?",
        reason="Cover the planned checks.",
    )
    go(
        services.answer_question,
        sup,
        audit,
        question=question,
        answer="conforming",
        reason="Record the outcome of the inspection.",
    )
    finding = record(audit, sup, question=question, respond_by=timezone.localdate())
    withdrawn = record(audit, sup, question=question, respond_by=timezone.localdate())
    go(services.withdraw_finding, sup, audit, finding=withdrawn, reason="Duplicate record.")
    prepare_and_sign(sup, audit, summary="Reviewed handover.")
    go(
        services.open_capa,
        sup,
        audit,
        finding=finding,
        title="Example",
        problem="Review.",
        reason="Plan corrective action.",
    )
    link = FindingLink.objects.get(finding=finding)
    go(services.unlink_record, manager, audit, link=link, reason="Record reviewed independently.")
    go(
        services.close_finding,
        sup,
        audit,
        finding=finding,
        note="Corrected and rechecked.",
        reason="The correction has been checked.",
    )
    go(services.acknowledge, manager, audit, reason="I have reviewed the approved report.")

    # This field has its own conditional UPDATE trigger. Probe it with that condition in place.
    with pytest.raises(DatabaseError) as refused, transaction.atomic():
        Audit.objects.filter(pk=audit.pk).update(laboratory=None)
    assert refused.value.__cause__.sqlstate == "P0001"

    # Each recorded step is checked in a state where it has been taken. A live finding's
    # withdrawal attribution and a withdrawn finding's closure are covered on their counterparts.
    items = [
        (audit, {"updated_at", "revision", "laboratory"}),
        (services.live_auditors(audit).get(), set()),
        (question, set()),
        (finding, {"withdrawn_by", "withdrawal_reason"}),
        (withdrawn, {"closed_at", "closed_by", "closure_note"}),
        (link, set()),
    ]
    for index, (row, mutable_or_inapplicable) in enumerate(items):
        row.refresh_from_db()
        original = row._meta.db_table
        temp = sql.Identifier(f"review_guard_sample_{index}")
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT ns.nspname, p.proname
                  FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
                  JOIN pg_namespace ns ON ns.oid = p.pronamespace
                 WHERE t.tgrelid = to_regclass(%s) AND NOT t.tgisinternal
                   AND t.tgenabled IN ('O', 'A')
                   -- The original unconditional row guard handles both UPDATE and DELETE.
                   AND (t.tgtype::int & (1 | 2 | 8 | 16)) = (1 | 2 | 8 | 16)
                   AND t.tgqual IS NULL
                """,
                [original],
            )
            (function,) = cursor.fetchall()
            cursor.execute(
                sql.SQL(
                    "CREATE TEMP TABLE {} ON COMMIT DROP AS SELECT * FROM {} WHERE id = %s"
                ).format(temp, sql.Identifier(original)),
                [row.pk],
            )
            cursor.execute(
                sql.SQL(
                    "CREATE TRIGGER review_guard BEFORE UPDATE OR DELETE ON {} "
                    "FOR EACH ROW EXECUTE FUNCTION {}()"
                ).format(temp, sql.Identifier(*function))
            )
            for field in row._meta.concrete_fields:
                if field.primary_key or field.name in mutable_or_inapplicable:
                    continue
                old = getattr(row, field.attname)
                replacement = None
                if old is None:
                    replacement = (
                        timezone.now() if field.get_internal_type() == "DateTimeField" else sup.pk
                    )
                statement = sql.SQL("UPDATE pg_temp.{} SET {} = %s").format(
                    temp, sql.Identifier(field.column)
                )
                with pytest.raises(DatabaseError) as refused, transaction.atomic():
                    cursor.execute(statement, [replacement])
                assert refused.value.__cause__.sqlstate == "P0001", (original, field.column)
            with pytest.raises(DatabaseError) as refused, transaction.atomic():
                cursor.execute(sql.SQL("DELETE FROM pg_temp.{}").format(temp))
            assert refused.value.__cause__.sqlstate == "P0001", original
