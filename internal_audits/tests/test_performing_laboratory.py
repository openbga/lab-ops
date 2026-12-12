"""Laboratory classifications belong to audits and programme items, never ticket grants."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction

from core import history, signoffs
from core.models import SignOff
from internal_audits import programme_services, services
from internal_audits.models import Audit, ProgrammeItem
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_pages import classes as classes
from internal_audits.tests.test_pages import main, record, url
from internal_audits.tests.test_programme_services import add, approve, edit, remove, write
from internal_audits.tests.test_review_programme_round2_approval import signature
from internal_audits.tests.test_services import acknowledge, events, sign, start_audit
from locations.models import PerformingLaboratory
from locations.quality import WHOLE
from nonconformance.tests.test_review_round1 import in_second_connection

pytestmark = pytest.mark.django_db


@pytest.fixture
def laboratory(db):
    return PerformingLaboratory.objects.create(code="SYN", name="Synthetic laboratory")


def test_audit_and_programme_edits_record_lab_only_changes_and_keep_omitted_scope(
    make_audit, plan_args, sup, laboratory
):
    audit = make_audit()
    programme = write(sup)
    item = add(programme, sup)
    assert audit.laboratory_id is item.laboratory_id is None

    def plan(**changes):
        return go(
            services.update_plan,
            sup,
            audit,
            **{**plan_args, "lead": sup, "reason": "Update coverage.", **changes},
        )

    plan(laboratory=laboratory)
    edit(programme, sup, item, laboratory=laboratory)
    event = events(audit, "internal_audit.plan_updated").get()
    assert event.before["laboratory_id"] is None and event.after["laboratory_id"] == laboratory.pk
    assert plan(title="Wider review").laboratory == laboratory
    assert edit(programme, sup, item, area="Wider review").laboratory == laboratory
    plan(laboratory=None, title="Wider review")
    edit(programme, sup, item, area="Wider review", laboratory=None)
    for family, subject, prefix in (("audit", audit, ""), ("programme", programme, "Item 1 · ")):
        seen = history.read_history(sup, family, subject.pk)
        assert not seen.incomplete
        assert seen.revisions[-1].changes == (
            history.Change(prefix + "Performing laboratory ID", str(laboratory.pk), None),
        )


def test_signed_audit_uses_stable_identity_and_retains_ticket_visibility(
    make_audit, sup, tech, manager, laboratory, make_ticket, client
):
    audit = start_audit(make_audit(laboratory=laboratory), sup)
    ticket = make_ticket(restricted=True)
    go(services.add_examined, sup, audit, kind="ticket", number=ticket.number, reason="Review.")
    audit = sign(audit, sup)
    report = services.report_sign_off(audit)
    assert signoffs.signed(report)["record"]["audit"]["laboratory_id"] == laboratory.pk
    with pytest.raises(DatabaseError), transaction.atomic():
        Audit.objects.filter(pk=audit.pk).update(laboratory=None)
    laboratory.name = "Renamed laboratory"
    laboratory.save(update_fields=["name"])
    audit = acknowledge(audit, manager)
    assert services.signature_matches(audit, report)
    ack = SignOff.objects.get(pk=audit.acknowledgement_sign_off_id)
    assert signoffs.signed(ack)["record"]["audit"]["laboratory_id"] == laboratory.pk
    assert services.signature_matches(audit, ack, acknowledgement=True)
    assert fresh(report).checksum == report.checksum
    client.force_login(tech)
    page = main(client.get(url("detail", audit.pk)))
    assert laboratory.name in page and ticket.number not in page
    assert ticket.number not in str(history.read_history(tech, "audit", audit.pk).current)


def test_revision_uses_signed_item_laboratory_even_after_edit_or_removal(
    modules_on, sup, aud, laboratory, client
):
    programme = write(aud)
    item = add(programme, aud, laboratory=laboratory)
    removed = add(programme, aud, area="Former area", laboratory=laboratory)
    approve(programme, sup)
    edit(programme, aud, item, laboratory=None)
    remove(programme, aud, removed)
    approve(programme, sup)
    PerformingLaboratory.objects.filter(pk=laboratory.pk).update(name="New name")
    client.force_login(aud)
    first, second = [
        client.get(url("programme-revision", programme.pk, number)) for number in (1, 2)
    ]
    assert first.context["facts"]["items"][0]["laboratory"]["id"] == laboratory.pk
    assert laboratory.name in main(first)
    assert second.context["facts"]["items"][0]["laboratory"]["id"] is None
    assert second.context["facts"]["removed"][0]["laboratory"]["id"] == laboratory.pk
    assert laboratory.name in main(second) and WHOLE in main(second)


def test_pre_laboratory_revision_is_checked_against_its_original_facts(modules_on, aud, sup):
    programme = write(aud)
    add(programme, aud)
    facts = programme_services.approval_facts(programme)
    del facts["items"][0]["laboratory"]
    receipt = signature(programme, sup, facts)
    approval = programme.approvals.create(number=1, sign_off_id=receipt.pk)
    programme.approved_revision, programme.status = 1, "approved"
    programme.save(update_fields=["approved_revision", "status"])
    programme.items.update(approved_in=1)
    assert programme_services.signed_approval(approval, receipt, programme) == facts
    assert fresh(receipt).checksum == receipt.checksum


def test_lists_group_active_and_retired_laboratories_without_duplicating_programmes(
    make_audit, classes, sup, tech, laboratory, client
):
    other = PerformingLaboratory.objects.create(code="EX", name="Example laboratory")
    programme = write(sup)
    for lab in (other, laboratory, laboratory):
        add(programme, sup, laboratory=lab)
    remove(programme, sup, add(programme, sup))
    empty = write(sup)
    whole = write(sup)
    add(whole, sup)
    audits = [start_audit(make_audit(laboratory=lab), sup) for lab in (laboratory, other, None)]
    findings = [record(audit, sup) for audit in audits]
    laboratory.is_active = False
    laboratory.save(update_fields=["is_active"])
    client.force_login(tech)

    def rows(route, **filters):
        response = client.get(url(route), {"show": "any", "sort": "laboratory", **filters})
        assert response.status_code == 200
        return list(response.context["page_obj"])

    for route, (retired, active, organization) in (("list", audits), ("finding-list", findings)):
        assert rows(route) == [active, retired, organization]
        assert rows(route, laboratory=laboratory.pk) == [retired]
        assert rows(route, laboratory="organization") == [organization]
        assert rows(route, laboratory="invalid") == []
    assert rows("programme-list") == [programme, whole, empty]
    assert rows("programme-list", laboratory="organization") == [whole]
    (matching,) = rows("programme-list", laboratory=laboratory.pk)
    assert matching == programme and matching.live_item_count == 3
    assert matching.laboratory_names == [other.name, laboratory.name]


def test_summary_counts_each_audit_once_and_each_programme_item_separately(
    make_audit, classes, laboratory, sup, tech, client
):
    today = services.laboratory_today()
    programme = write(sup, period_from=today, period_to=today + timedelta(days=80))
    items = [add(programme, sup, laboratory=lab) for lab in (laboratory, None)]
    approve(programme, sup)
    audit = start_audit(make_audit(items=items, laboratory=laboratory), sup)
    record(audit, sup)
    sign(audit, sup)
    start_audit(make_audit(), sup)
    client.force_login(tech)
    counts = client.get(url("summary")).context["counts"]
    rows = {row["laboratory_id"]: row for row in counts["laboratories"]}
    whole, named = rows[None], rows[laboratory.pk]
    assert whole["label"] == WHOLE and whole["started"] == 1
    assert whole["due"] == named["due"] == 2
    assert named["label"] == laboratory.name
    assert named["started"] == named["reported"] == named["findings"] == 1
    assert whole["reported"] == whole["findings"] == 0


def test_plan_and_finding_actions_preselect_source_and_preserve_retired_edits(
    make_audit, classes, laboratory, sup, client
):
    today = services.laboratory_today()
    programme = write(sup, period_from=today, period_to=today + timedelta(days=80))
    item = add(programme, sup, laboratory=laboratory)
    approve(programme, sup)
    client.force_login(sup)
    plan = client.get(url("create"), {"item": item.pk})
    assert plan.context["form"]["laboratory"].value() == laboratory.pk
    assert make_audit(items=[item]).laboratory == laboratory
    assert make_audit(items=[item], laboratory=None).laboratory is None
    audit = start_audit(make_audit(laboratory=laboratory), sup)
    finding = record(audit, sup)
    for route in ("finding-nc", "finding-capa"):
        page = client.get(url(route, audit.pk, finding.pk))
        assert page.context["form"]["laboratory"].value() == laboratory.pk
    args = {"finding": finding, "reason": "Investigate.", "title": "Follow-up"}
    nc = go(
        services.open_nonconformance, sup, audit, **args, description="Review.", severity="minor"
    )
    capa = go(services.open_capa, sup, audit, **args, problem="Review.")
    assert nc.laboratory == capa.laboratory == laboratory
    PerformingLaboratory.objects.filter(pk=laboratory.pk).update(is_active=False)
    assert make_audit(items=[item]).laboratory is None
    retired = go(services.open_capa, sup, audit, **args, problem="Further review.")
    assert retired.laboratory is None
    for route in (url("plan", audit.pk), url("programme-item-edit", programme.pk, item.pk)):
        field = client.get(route).context["form"]["laboratory"]
        assert field.value() == laboratory.pk and laboratory in field.field.queryset
    for create in (make_audit, lambda **args: add(programme, sup, **args)):
        with pytest.raises(ValidationError, match="active performing laboratory"):
            create(laboratory=laboratory)


@pytest.mark.django_db(transaction=True)
def test_retirement_cannot_race_lab_selection(make_audit, sup, laboratory):
    programme = write(sup)

    def retire():
        PerformingLaboratory.objects.filter(pk=laboratory.pk).update(is_active=False)

    for create in (make_audit, lambda **args: add(programme, sup, **args)):
        with transaction.atomic():
            create(laboratory=laboratory)
            assert not in_second_connection(retire)
    assert in_second_connection(retire)
    assert ProgrammeItem.objects.get().laboratory_id == laboratory.pk


@pytest.mark.django_db(transaction=True)
def test_migration_refuses_to_erase_laboratory_assignments(make_audit, laboratory):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    audit = make_audit(laboratory=laboratory)
    executor = MigrationExecutor(connection)
    try:
        with pytest.raises(DatabaseError, match="Laboratory assignments exist"):
            executor.migrate([("internal_audits", "0003_programme")])
        assert fresh(audit).laboratory == laboratory
    finally:
        MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes())
