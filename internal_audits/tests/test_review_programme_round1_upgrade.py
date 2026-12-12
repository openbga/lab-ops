"""Upgrade and demonstration behaviour for the first release of audit programmes."""

from datetime import date

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core import modules, signoffs
from core.audit import record_event
from core.models import AuditEvent, Lab, LabModule, SignOff
from internal_audits import coverage, services
from internal_audits.models import Audit, AuditCoverage, Programme, ProgrammeApproval, ProgrammeItem
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.previous_release import pre_laboratory_worker
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_programme_services import add, approve, write
from internal_audits.tests.test_review_examined_round1_seed import seed as seed

pytestmark = pytest.mark.django_db
BEFORE = [("internal_audits", "0002_examined")]
CURRENT = ("internal_audits", "0003_programme")
NEW_TABLES = {
    m._meta.db_table for m in (Programme, ProgrammeItem, ProgrammeApproval, AuditCoverage)
}


def programme_snapshot():
    return [
        list(rows.order_by("pk").values())
        for rows in (
            Programme.objects.all(),
            ProgrammeItem.objects.all(),
            ProgrammeApproval.objects.all(),
            AuditCoverage.objects.all(),
            SignOff.objects.filter(record_type="internal_audits.programme"),
            AuditEvent.objects.filter(action__startswith="audit_programme."),
        )
    ]


def test_public_seed_writes_two_distinct_approvals_and_four_plans_once(seed):
    assert not Lab.objects.exists()
    assert not Programme.objects.exists()
    seed()
    programme = Programme.objects.get()
    # The shared seed fixture fixes the story's clock on 6 December 2026.
    assert (programme.period_from, programme.period_to) == (date(2026, 4, 1), date(2027, 3, 31))
    assert programme.approved_revision == 2 and programme.status == "approved"
    areas = [
        "Specimen reception",
        "Client services",
        "Technical area",
        "Quality office",
        "Reporting",
    ]
    links = AuditCoverage.objects.filter(removed_at__isnull=True)
    assert sorted(links.values_list("item__area", "audit__status")) == sorted(
        zip(areas[:4], ["closed", "reported", "in_progress", "planned"], strict=True)
    )
    assert links.count() == Audit.objects.count() == 4
    assert list(programme.items.order_by("number").values_list("area", "approved_in")) == list(
        zip(areas, [1, 1, 1, 1, 2], strict=True)
    )
    assert list(programme.approvals.values_list("number", flat=True)) == [1, 2]
    for revision in programme.approvals.all():
        signature = SignOff.objects.get(pk=revision.sign_off_id)
        assert signoffs.intact(signature)
        assert signature.meaning == "approved"
        assert signature.signer_username == "demo_admin"
        facts = signoffs.signed(signature)["record"]
        assert facts["revision"] == revision.number
        assert [item["area"] for item in facts["items"]] == areas[: 3 + revision.number]
    rows = coverage.programme_coverage(programme, date(2026, 12, 6), Audit.objects.all())
    assert {row.item.area: [part.label for part in row.windows] for row in rows} == {
        "Specimen reception": ["Audited", "Due"],
        "Client services": ["Audited"],
        "Technical area": ["Overdue", "Overdue", "In progress", "Not yet due"],
        "Quality office": ["Planned"],
        "Reporting": ["Due"],
    }
    before = programme_snapshot()
    seed()
    assert programme_snapshot() == before
    assert Audit.objects.count() == 4


def test_existing_programme_with_matching_demo_names_stays_independent(seed, sup):
    LabModule.objects.create(key="internal_audits", revision=1, is_enabled=True)
    programme = write(sup, title="Internal audit programme")
    add(programme, sup, area="Specimen reception")
    approve(programme, sup)
    before = programme_snapshot()
    for _ in range(2):
        seed()
        assert Audit.objects.count() == 4
        assert programme_snapshot() == before


def test_disabled_module_defers_programme_and_all_four_plans(seed):
    LabModule.objects.create(key="internal_audits", revision=4, is_enabled=False)
    for _ in range(2):
        seed()
        assert not modules.is_enabled("internal_audits")
        assert not Audit.objects.exists()
        assert not any(programme_snapshot())
    LabModule.objects.filter(key="internal_audits").update(revision=5, is_enabled=True)
    seed()
    assert ProgrammeApproval.objects.count() == 2
    assert AuditCoverage.objects.count() == Audit.objects.count() == 4


def pre_upgrade_plan(old, sup, plan_args):
    model = old.apps.get_model("internal_audits", "Audit")
    auditor = old.apps.get_model("internal_audits", "AuditAuditor")
    attrs = plan_args.copy()
    attrs["team_id"] = attrs.pop("team").pk
    attrs["manager_id"] = attrs.pop("manager").pk
    with transaction.atomic():
        saved = model.objects.create(**attrs, created_by_id=sup.pk)
        saved.number = f"AUD-{saved.pk:06d}"
        saved.save(update_fields=["number"])
        auditor.objects.create(audit_id=saved.pk, user_id=sup.pk, added_by_id=sup.pk, is_lead=True)
        payload = {
            **attrs,
            "number": saved.number,
            "planned_from": saved.planned_from.isoformat(),
            "planned_to": saved.planned_to.isoformat(),
            "lead_id": sup.pk,
            "auditor_ids": [sup.pk],
        }
        record_event(actor=sup, action="internal_audit.created", obj=saved, after=payload)
    return Audit.objects.defer("laboratory").get(pk=saved.pk)


def sign_report(audit, sup):
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    return prepare_and_sign(sup, audit, summary="Legacy work reviewed.")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("signed_before", [False, True], ids=["planned", "reported"])
def test_a_pre_programme_audit_survives_upgrade_and_acknowledgement(
    modules_on, sup, plan_args, manager, client, signed_before
):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = MigrationExecutor(connection).migrate(BEFORE)
        assert NEW_TABLES.isdisjoint(connection.introspection.table_names())
        audit = pre_upgrade_plan(old, sup, plan_args)
        if signed_before:
            with pre_laboratory_worker():
                audit = sign_report(audit, sup)
            old_signature = services.report_sign_off(audit)
            content, checksum = old_signature.content, old_signature.checksum
        original = old.apps.get_model("internal_audits", "Audit").objects.values().get(pk=audit.pk)
        events = list(AuditEvent.objects.filter(object_id=str(audit.pk)).order_by("id").values())
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert NEW_TABLES <= set(connection.introspection.table_names())
    assert Audit.objects.values().get(pk=audit.pk) == {**original, "laboratory_id": None}
    audit = fresh(audit)
    assert (
        list(AuditEvent.objects.filter(object_id=str(audit.pk)).order_by("id").values()) == events
    )
    assert not any(programme_snapshot())
    client.force_login(sup)
    assert client.get(url("detail", audit.pk)).status_code == 200
    if signed_before:
        assert (fresh(old_signature).content, fresh(old_signature).checksum) == (content, checksum)
    else:
        assert client.get(url("plan", audit.pk)).context["form"]["items"].value() == []
        programme = write(sup)
        item = add(programme, sup)
        approve(programme, sup)
        go(
            services.update_plan,
            sup,
            audit,
            **plan_args,
            lead=sup,
            items=[item],
            reason="Align the scope with the programme.",
        )
        assert AuditCoverage.objects.get().item_id == item.pk
        audit = sign_report(audit, sup)
    signature = services.report_sign_off(audit)
    assert signoffs.intact(signature)
    if not signed_before:
        assert programme.number not in signature.content
        assert "programme_item_ids" not in signature.content
    closed = go(services.acknowledge, manager, audit, reason="I have reviewed the approved report.")
    ack = SignOff.objects.get(pk=closed.acknowledgement_sign_off_id)
    assert closed.status == "closed" and signoffs.intact(ack)
    report_reference = signoffs.signed(ack)["record"]["report"]
    assert (report_reference["sign_off_id"], report_reference["checksum"]) == (
        signature.pk,
        signature.checksum,
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("signed", [False, True], ids=["draft", "approved"])
def test_reversal_refusal_preserves_migration_and_all_programme_history(make_audit, sup, signed):
    programme = write(sup)
    if signed:
        item = add(programme, sup)
        approve(programme, sup)
        make_audit(items=[item])
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    before = programme_snapshot()
    try:
        with pytest.raises(DatabaseError, match="Audit programmes exist"):
            MigrationExecutor(connection).migrate(BEFORE)
        assert CURRENT in MigrationExecutor(connection).recorder.applied_migrations()
        assert NEW_TABLES <= set(connection.introspection.table_names())
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert programme_snapshot() == before
