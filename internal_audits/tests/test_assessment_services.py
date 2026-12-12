"""Synthetic visits exercise the shared revision, authorizations, dates and database guards."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from core import history
from core.models import AuditEvent, ChangeReason, LabModule, RecordRevision
from core.modules import ModuleOff
from internal_audits import assessment_selectors as selectors
from internal_audits import assessment_services as visits
from internal_audits.models import ExternalAssessment, ExternalFinding
from internal_audits.tests.conftest import fresh, grant_audit, today
from locations.models import PerformingLaboratory
from nonconformance.tests.test_review_round1 import in_second_connection

pytestmark = pytest.mark.django_db


def details(**changes):
    return {
        "kind": ExternalAssessment.Kind.INSPECTION,
        "body": "Example board",
        "visited_on": today() - timedelta(days=7),
        "laboratory": None,
        **changes,
    }


@pytest.fixture
def visit(modules_on, sup):
    return visits.create_assessment(actor=sup, **details())


def finding_data(owner, **changes):
    return {
        "reference": "SYN-1",
        "statement": "An archived directory was missing.",
        "owner": owner,
        "plan": "Replace the directory.",
        "due_on": today() - timedelta(days=1),
        "reason": "Record the visit findings.",
        **changes,
    }


def change(fn, actor, visit, **values):
    return fn(actor=actor, assessment=visit, expected_revision=fresh(visit).revision, **values)


@pytest.fixture
def finding(visit, aud, tech):
    return change(visits.add_finding, aud, visit, **finding_data(tech))


def test_staff_scope_and_expiring_capability(
    visit, finding, sup, admin, tech, aud, portal, no_role
):
    for reader in (sup, admin, tech, aud):
        assert selectors.staff_assessments(reader).get() == visit
        assert selectors.staff_findings(reader).get() == finding
    for excluded in (portal, grant_audit(no_role)):
        with pytest.raises(PermissionDenied):
            selectors.staff_assessments(excluded)
        with pytest.raises(PermissionDenied):
            selectors.staff_findings(excluded)
        with pytest.raises(PermissionDenied):
            history.read_history(excluded, visits.FAMILY, visit.pk)
        assert not visits.can_manage(excluded)
    assert visits.can_manage(sup) and visits.can_manage(admin) and visits.can_manage(aud)
    assert not visits.can_manage(tech)
    with pytest.raises(PermissionDenied):
        change(visits.withdraw_finding, tech, visit, finding=finding, reason="Owner only.")
    permission = aud.user_permissions.get()
    CapabilityEnd.objects.create(
        user=aud, permission=permission, ends_at=timezone.now() - timedelta(days=1)
    )
    assert not visits.can_manage(aud)
    with pytest.raises(PermissionDenied):
        change(visits.withdraw_finding, aud, visit, finding=finding, reason="Grant expired.")
    role = aud.groups.get()
    role.permissions.add(permission)
    assert visits.can_manage(aud)
    change(visits.withdraw_finding, aud, visit, finding=finding, reason="Duplicate.")
    role.permissions.remove(permission)
    assert not visits.can_manage(aud)
    User.objects.filter(pk=sup.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        selectors.staff_assessments(sup)
    with pytest.raises(PermissionDenied):
        visits.create_assessment(actor=sup, **details())


def test_switch_gates_services_lists_and_history(visit, sup):
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    with pytest.raises(ModuleOff):
        selectors.staff_assessments(sup)
    with pytest.raises(ModuleOff):
        selectors.staff_findings(sup)
    with pytest.raises(ModuleOff):
        visits.create_assessment(actor=sup, **details())
    with pytest.raises(ModuleOff):
        change(visits.add_finding, sup, visit, **finding_data(sup))
    with pytest.raises(ModuleOff):
        history.read_history(sup, visits.FAMILY, visit.pk)


def test_one_revision_and_attributed_history(visit, finding, sup, aud, tech, monkeypatch):
    assert visit.number == f"EXT-{visit.pk:06d}"
    assert finding.is_open and finding.number == f"{visit.number}-F{finding.pk}"
    assert fresh(visit).revision == 2
    reason = ChangeReason.objects.create(text="Revise the plan.")
    updated = change(
        visits.update_finding,
        sup,
        visit,
        finding=finding,
        **finding_data(aud, plan="Restore the archive.", reason=reason),
    )
    assert updated.owner == aud
    reason.text = "New wording."
    reason.save()
    completed = change(
        visits.complete_finding,
        aud,
        visit,
        finding=finding,
        completion_note="Archive restored.",
        reason="Replacement confirmed.",
    )
    assert not completed.is_open and completed.completed_by == aud
    seen = history.read_history(tech, visits.FAMILY, visit.pk)
    assert not seen.incomplete
    assert [row.number for row in seen.revisions] == [1, 2, 3, 4]
    assert seen.revisions[2].reason == "Revise the plan."
    assert history.Change(
        f"Finding F{finding.pk} · Plan of correction", finding.plan, updated.plan
    ) in seen.compare(2, 3)
    for row, actor in zip(seen.revisions, [sup, aud, sup, aud], strict=True):
        event = AuditEvent.objects.get(pk=row.event_ids[0])
        assert event.object_type == visit._meta.label_lower
        assert event.object_id == str(visit.pk)
        assert event.actor == actor and event.reason == row.reason
    monkeypatch.setattr(visits, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="event"):
        change(visits.add_finding, sup, visit, **finding_data(tech))
    assert fresh(visit).revision == 4 and visit.findings.count() == 1
    assert history.read_history(tech, visits.FAMILY, visit.pk).boundary == seen.boundary


def test_stale_parent_and_foreign_or_ended_findings(visit, finding, sup):
    other = visits.create_assessment(actor=sup, **details())
    with pytest.raises(ValidationError, match="changed"):
        visits.withdraw_finding(
            actor=sup, assessment=visit, finding=finding, expected_revision=1, reason="Duplicate."
        )
    with pytest.raises(Http404):
        change(visits.withdraw_finding, sup, other, finding=finding, reason="Wrong parent.")
    with pytest.raises(ValidationError, match="reason"):
        change(visits.withdraw_finding, sup, visit, finding=finding, reason="   ")
    with pytest.raises(ValidationError, match="completion_note"):
        change(
            visits.complete_finding,
            sup,
            visit,
            finding=finding,
            completion_note=" ",
            reason="Done.",
        )
    withdrawn = change(visits.withdraw_finding, sup, visit, finding=finding, reason="Duplicate.")
    assert not withdrawn.is_open and withdrawn.withdrawn_by == sup
    for fn, values in (
        (visits.update_finding, finding_data(sup)),
        (visits.complete_finding, {"completion_note": "Complete.", "reason": "Finished."}),
        (visits.withdraw_finding, {"reason": "Second withdrawal."}),
    ):
        with pytest.raises(ValidationError, match="withdrawn"):
            change(fn, sup, visit, finding=finding, **values)
    assert fresh(visit).revision == 3 and fresh(other).revision == 1


def test_dates_retired_laboratories_and_archived_findings(visit, finding, sup):
    laboratory = PerformingLaboratory.objects.create(code="SYN", name="Synthetic")

    def correct(**values):
        return change(
            visits.update_assessment, sup, visit, **details(**values), reason="Correct visit."
        )

    with pytest.raises(ValidationError, match="correct it first"):
        correct(visited_on=today())
    change(visits.withdraw_finding, sup, visit, finding=finding, reason="Wrong visit.")
    corrected = correct(visited_on=today(), laboratory=laboratory)
    assert corrected.visited_on == today()
    PerformingLaboratory.objects.filter(pk=laboratory.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="laboratory"):
        visits.create_assessment(actor=sup, **details(laboratory=laboratory))
    retained = correct(laboratory=laboratory, kind="accreditation")
    assert retained.laboratory == laboratory and retained.kind == "accreditation"
    assert correct().laboratory is None
    other = change(visits.add_finding, sup, visit, **finding_data(sup))
    change(
        visits.complete_finding,
        sup,
        visit,
        finding=other,
        completion_note="Done.",
        reason="Checked.",
    )
    with pytest.raises(ValidationError, match="due date is fixed"):
        correct(visited_on=today())
    distant = today() + timedelta(days=800)
    assert (
        change(visits.add_finding, sup, visit, **finding_data(sup, due_on=distant)).due_on
        == distant
    )


def test_invalid_details_and_owners_are_rejected(visit, sup, tech, no_role, portal):
    for values in ({"kind": "other"}, {"body": " "}, {"visited_on": today() + timedelta(days=1)}):
        with pytest.raises(ValidationError):
            visits.create_assessment(actor=sup, **details(**values))
    User.objects.filter(pk=tech.pk).update(is_active=False)
    for owner in (None, portal, no_role, tech):
        with pytest.raises(ValidationError, match="owner"):
            change(visits.add_finding, sup, visit, **finding_data(owner))
    for values in (
        {"reference": " "},
        {"statement": "x" * 4001},
        {"plan": ""},
        {"due_on": visit.visited_on - timedelta(days=1)},
        {"reason": ""},
    ):
        with pytest.raises(ValidationError):
            change(visits.add_finding, sup, visit, **finding_data(sup, **values))
    assert not visit.findings.exists()
    assert fresh(visit).revision == 1


def test_schema_preserves_visit_dates_authorship_and_outcome(visit, finding, sup):
    visits_qs = ExternalAssessment.objects.filter(pk=visit.pk)
    findings = ExternalFinding.objects.filter(pk=finding.pk)
    for operation in (
        lambda: visits_qs.update(created_by=finding.created_by, revision=3),
        lambda: visits_qs.update(visited_on=today(), revision=3),
        lambda: findings.update(due_on=visit.visited_on - timedelta(days=1)),
        lambda: findings.update(completed_at=timezone.now()),
        lambda: findings.update(
            statement="Changed",
            completed_at=timezone.now(),
            completed_by=sup,
            completion_note="Done.",
        ),
        lambda: findings.update(created_by=sup),
        lambda: findings.delete(),
        lambda: RecordRevision.objects.filter(family=visits.FAMILY).update(reason="Overwritten"),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            operation()
    change(
        visits.complete_finding,
        sup,
        visit,
        finding=finding,
        completion_note="Done.",
        reason="Checked.",
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        findings.update(plan="Changed.")
    migration = import_module("internal_audits.migrations.0005_external_assessments").Migration
    with (
        pytest.raises(DatabaseError, match="cannot be reversed"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(migration.operations[-1].reverse_sql)


@pytest.mark.django_db(transaction=True)
def test_finding_edit_holds_visit_and_owner_until_commit(visit, sup, tech):
    with transaction.atomic():
        change(visits.add_finding, sup, visit, **finding_data(tech))
        assert not in_second_connection(
            lambda: ExternalAssessment.objects.select_for_update().get(pk=visit.pk)
        )
        assert not in_second_connection(lambda: tech.groups.clear())
