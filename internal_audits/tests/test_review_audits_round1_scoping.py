"""Parent-child address consistency and the installed PostgreSQL update-guard coverage."""

import re
from datetime import date

import pytest
from django.db import connection
from django.urls import resolve, reverse

from internal_audits.models import (
    Audit,
    AuditAuditor,
    ChecklistQuestion,
    ExternalAssessment,
    Finding,
    FindingLink,
)
from internal_audits.tests.test_assessment_pages import record_visit
from internal_audits.tests.test_review_audits_round1_access import addresses as addresses
from internal_audits.tests.test_review_audits_round1_access import (
    method_not_allowed,
    record_external_finding,
)

pytestmark = pytest.mark.django_db


def test_nested_addresses_require_the_same_audit_and_finding(client, addresses, sup, make_audit):
    # The supervisor can read and plan both audits. A child has only one canonical parent.
    client.force_login(sup)
    other = make_audit()
    # Programme routes take another programme as their parent (review round 2: audit and
    # programme ids come from separate sequences, so an audit's id may name this programme).
    from internal_audits import programme_services

    other_programme = programme_services.create_programme(
        actor=sup,
        title="Another synthetic programme",
        period_from=date(2026, 1, 1),
        period_to=date(2026, 12, 31),
        approach="Example.",
    )
    other_assessment = record_visit(sup, body="Another assessing body")
    other_parents = {"programme": other_programme.pk, "external": other_assessment.pk}
    nested = {
        name: resolve(address).kwargs
        for name, address in addresses.items()
        if len(resolve(address).kwargs) > 1 and name not in {"nc-detail", "capa-detail"}
    }
    cases = [
        (name, {**fields, "pk": other_parents.get(name.split("-")[0], other.pk)})
        for name, fields in nested.items()
    ]
    unlink = nested["finding-unlink"]
    another_finding = resolve(addresses["finding-close"]).kwargs
    cases.append(("finding-unlink", {**unlink, **another_finding}))
    external_unlink = nested["external-link-remove"]
    assessment = ExternalAssessment.objects.get(pk=external_unlink["pk"])
    other_finding = record_external_finding(assessment, sup, reference="A.2")
    cases.append(("external-link-remove", {**external_unlink, "finding_pk": other_finding.pk}))
    audit_revisions = dict(Audit.objects.values_list("pk", "revision"))
    assessment_revisions = dict(ExternalAssessment.objects.values_list("pk", "revision"))
    for name, fields in cases:
        address = reverse(f"internal_audits:{name}", kwargs=fields)
        for method in ("get", "head", "post"):
            response = getattr(client, method)(address)
            expected = 405 if method_not_allowed(name, method) else 404
            assert response.status_code == expected, (name, method)
            assert "no-store" in response.headers["Cache-Control"]
    assert dict(Audit.objects.values_list("pk", "revision")) == audit_revisions
    assert dict(ExternalAssessment.objects.values_list("pk", "revision")) == assessment_revisions


def test_installed_update_guards_cover_recorded_steps_and_report_fields():
    # These are the declared BEFORE UPDATE guards from 0001 as installed on PostgreSQL.
    # This complements the behavioral checks of ordinary follow-up and rejected updates.
    checks = {
        Audit: {
            "number",
            "created_by_id",
            "created_at",
            "started_at",
            "started_by_id",
            "report_sign_off_id",
            "reported_at",
            "summary",
            "acknowledgement_sign_off_id",
            "acknowledged_at",
            "manager_id",
            "closed_at",
            "status",
            "title",
            "areas",
            "processes",
            "requirements",
            "criteria",
            "planned_from",
            "planned_to",
            "team_id",
        },
        AuditAuditor: {
            "audit_id",
            "user_id",
            "added_by_id",
            "added_at",
            "stated_at",
            "stated_in_team",
            "statement_reason",
            "removed_at",
            "removed_by_id",
            "is_lead",
        },
        ChecklistQuestion: {"audit_id", "number", "added_by_id", "added_at"},
        Finding: {
            "audit_id",
            "number",
            "recorded_by_id",
            "recorded_at",
            "withdrawn_at",
            "withdrawn_by_id",
            "withdrawal_reason",
            "closed_at",
            "closed_by_id",
            "closure_note",
            "statement",
            "finding_class",
            "needs_action",
            "requirement",
            "evidence",
            "respond_by",
            "question_id",
        },
        FindingLink: {
            "finding_id",
            "nonconformance_id",
            "capa_id",
            "opened_from_finding",
            "added_by_id",
            "added_at",
        },
    }
    with connection.cursor() as cursor:
        for model, fields in checks.items():
            table = model._meta.db_table
            cursor.execute(
                """
                SELECT p.prosrc FROM pg_trigger t
                JOIN pg_proc p ON p.oid = t.tgfoid
                JOIN information_schema.triggers i ON i.trigger_name = t.tgname
                 AND i.event_object_table = %s AND i.event_object_schema = current_schema()
                WHERE t.tgrelid = to_regclass(%s) AND t.tgenabled IN ('A', 'O')
                  AND i.event_manipulation = 'UPDATE' AND i.action_timing = 'BEFORE'
                """,
                [table, table],
            )
            definition = " ".join(row[0] for row in cursor.fetchall())
            compared = set(re.findall(r"NEW\.(\w+) IS DISTINCT FROM OLD\.\1\b", definition))
            assert fields <= compared, (table, fields - compared)
            if model in (AuditAuditor, ChecklistQuestion):
                # These guards reject the whole row once the report exists, including answer
                # text/notes, attribution and removal timestamps absent from the field clauses.
                assert "OR internal_audits_reported(OLD.audit_id) THEN" in definition
            if model in (ChecklistQuestion, FindingLink):
                assert "OR OLD.removed_at IS NOT NULL" in definition
