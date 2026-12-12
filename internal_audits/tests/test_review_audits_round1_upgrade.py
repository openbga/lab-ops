"""Internal audits on a database with prior CAPAs, on rollback, and in the demonstration."""

from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from accounts.roles import AUDIT_CAPABILITY
from core import modules, seeding, signoffs
from core.models import AuditEvent, Lab, LabModule, SignOff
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
from nonconformance.models import Capa

pytestmark = pytest.mark.django_db

AUDIT_TABLES = {
    model._meta.db_table
    for model in (Audit, AuditAuditor, AuditSettings, ChecklistQuestion, Finding, FindingLink)
}
AUDIT_MIGRATION = ("internal_audits", "0001_initial")
AUDIT_ZERO = [("internal_audits", None)]
NC_PREVIOUS = [("nonconformance", "0010_recurrence_watch")]


@pytest.mark.django_db(transaction=True)
def test_prior_capa_survives_rollback_and_forward_and_opens_on_its_page(sup, client):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(AUDIT_ZERO)
        old = MigrationExecutor(connection).migrate(NC_PREVIOUS)
        assert AUDIT_TABLES.isdisjoint(connection.introspection.table_names())
        old_capa = old.apps.get_model("nonconformance", "Capa")
        assert "audit" not in dict(old_capa._meta.get_field("origin").choices)
        saved = old_capa.objects.create(
            number="CAPA-001427",
            origin="preventive",
            title="Synthetic receiving check",
            problem="Specimen handoffs will use a second check.",
            owner_id=sup.pk,
            raised_by_id=sup.pk,
        )
        before = old_capa.objects.values().get(pk=saved.pk)
    finally:
        MigrationExecutor(connection).migrate(latest)

    assert AUDIT_TABLES <= set(connection.introspection.table_names())
    assert dict(Capa._meta.get_field("origin").choices)["audit"] == "Audit finding"
    assert Capa.objects.values().get(pk=saved.pk) == {**before, "laboratory_id": None}
    assert not AuditSettings.objects.exists()
    assert not modules.is_enabled("internal_audits")
    LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)
    client.force_login(sup)
    for audits_enabled in (False, True):
        if audits_enabled:
            LabModule.objects.create(key="internal_audits", is_enabled=True, revision=1)
        response = client.get(reverse("nonconformance:capa-detail", args=[saved.pk]))
        assert response.status_code == 200
        assert saved.title in response.content.decode()
        assert response.context["audit_findings"] == []


@pytest.mark.django_db(transaction=True)
def test_capability_reversal_removes_grants_and_ends_and_reapplication_grants_nobody(tech):
    permissions = Permission.objects.filter(content_type__app_label="accounts")
    capability = permissions.get(codename=AUDIT_CAPABILITY)
    other = permissions.get(codename="approve_forms")
    group = Group.objects.get(name="technical")
    tech.user_permissions.add(capability, other)
    group.permissions.add(capability, other)
    ends_at = timezone.now() + timedelta(days=3)
    with transaction.atomic():
        for permission in (capability, other):
            CapabilityEnd.objects.create(user=tech, permission=permission, ends_at=ends_at)

    try:
        call_command("migrate", "accounts", "0014_document_approver_capabilities", verbosity=0)
        assert not permissions.filter(codename=AUDIT_CAPABILITY).exists()
        assert not CapabilityEnd.objects.filter(permission_id=capability.pk).exists()
    finally:
        call_command("migrate", verbosity=0)

    restored = permissions.get(codename=AUDIT_CAPABILITY)
    assert restored.name == "Can conduct internal audits"
    assert not restored.user_set.exists()
    assert not restored.group_set.exists()
    assert tech.user_permissions.filter(pk=other.pk).exists()
    assert group.permissions.filter(pk=other.pk).exists()
    assert CapabilityEnd.objects.get(user=tech, permission=other).ends_at == ends_at


@pytest.mark.django_db(transaction=True)
def test_a_committed_audit_prevents_reversal_and_keeps_its_records(make_audit):
    audit = make_audit()
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="Internal audits exist"):
            MigrationExecutor(connection).migrate(AUDIT_ZERO)
        assert AUDIT_MIGRATION in MigrationExecutor(connection).recorder.applied_migrations()
        assert AUDIT_TABLES <= set(connection.introspection.table_names())
        assert Audit.objects.only("number").get(pk=audit.pk).number == audit.number
        assert AuditAuditor.objects.filter(audit=audit, is_lead=True).count() == 1
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.fixture
def run_seed(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "Synthetic lab reference 40276")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "Separate synthetic reference 83914")

    def run():
        call_command("seed_demo", stdout=StringIO(), verbosity=0)

    return run


def demo_snapshot():
    audit_events = AuditEvent.objects.filter(action__startswith="internal_audit.")
    signatures = SignOff.objects.filter(record_type="internal_audits.audit")
    return [
        list(records.order_by("pk").values())
        for records in (
            Audit.objects.all(),
            AuditAuditor.objects.all(),
            AuditSettings.objects.all(),
            ChecklistQuestion.objects.all(),
            Finding.objects.all(),
            FindingLink.objects.all(),
            signatures,
            audit_events,
            LabModule.objects.filter(key="internal_audits"),
        )
    ]


def test_fresh_seed_creates_documented_examples_once_and_preserves_them_on_repeat(run_seed):
    assert not Lab.objects.exists()
    assert not Audit.objects.exists()
    run_seed()

    assert modules.is_enabled("internal_audits")
    assert sorted(Audit.objects.values_list("status", flat=True)) == sorted(AuditStatus.values)
    classes = AuditSettings.objects.get(pk=1)
    assert classes.action_classes == ["Major nonconformity", "Minor nonconformity"]
    assert classes.other_classes == ["Observation", "Opportunity for improvement"]
    capability = Permission.objects.get(
        content_type__app_label="accounts", codename=AUDIT_CAPABILITY
    )
    assert not capability.user_set.exists() and not capability.group_set.exists()
    links = FindingLink.objects.filter(removed_at__isnull=True, opened_from_finding=False)
    assert links.get(nonconformance__isnull=False).finding.audit.status == AuditStatus.CLOSED
    assert links.get(capa__isnull=False).finding.audit.status == AuditStatus.REPORTED
    closed = Audit.objects.get(status=AuditStatus.CLOSED)
    reported = Audit.objects.get(status=AuditStatus.REPORTED)
    assert closed.findings.count() == closed.findings.filter(closed_at__isnull=False).count() == 2
    assert closed.acknowledgement_sign_off_id and reported.acknowledgement_sign_off_id is None
    signatures = SignOff.objects.filter(record_type="internal_audits.audit")
    assert signatures.count() == 3 and all(signoffs.intact(signature) for signature in signatures)
    before = demo_snapshot()

    run_seed()
    assert demo_snapshot() == before


@pytest.fixture
def previous_demo(run_seed, monkeypatch):
    # The previous release has the same demonstration apps except internal audits.
    with monkeypatch.context() as previous:
        previous.setattr(
            seeding,
            "SEED_APPS",
            tuple(app for app in seeding.SEED_APPS if app != "internal_audits"),
        )
        run_seed()
    assert not Audit.objects.exists() and Capa.objects.exists()


def test_upgraded_seed_runs_with_preexisting_quality_records_and_their_module_off(
    run_seed, previous_demo
):
    switch = LabModule.objects.get(key="nonconformance")
    modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key=switch.key,
        enabled=False,
        expected_revision=switch.revision,
        reason="Synthetic demonstration runs without the quality records module.",
    )

    run_seed()
    assert not modules.is_enabled("nonconformance")
    assert not FindingLink.objects.exists()


def test_first_audit_seed_on_a_demo_with_custom_finding_classes_keeps_them(run_seed, previous_demo):
    modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key="internal_audits",
        enabled=True,
        expected_revision=0,
        reason="Synthetic demonstration is ready to use local audit classes.",
    )
    services.save_settings(
        actor=User.objects.get(username="demo_supervisor"),
        expected_revision=0,
        action_classes="Corrective action required",
        other_classes="Suggested improvement",
    )
    classes_before = AuditSettings.objects.values().get()

    run_seed()
    assert AuditSettings.objects.values().get() == classes_before
