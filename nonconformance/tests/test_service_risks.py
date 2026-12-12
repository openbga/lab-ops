"""The register is staff-only and every saved assignment or review is permanent."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404
from django.urls import reverse

from core import history
from core.models import AuditEvent, RecordRevision
from jobs.actor import system_account
from nonconformance import capa_services, risks
from nonconformance.models import Capa, CapaAction, CapaOrigin, ServiceRisk, ServiceRiskReview
from nonconformance.tests.test_review_trends_round3_writers import (
    background,
    wait_for_database_lock,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]
FRIDAY = date(2026, 12, 18)
TRIAL = "The backup courier completed a Friday trial on time."
REASON = "Backup cover is now in place."


@pytest.fixture
def details(tech):
    return dict(
        description="One courier covers the Friday route.",
        action="Try a backup route.",
        owner=tech,
        first_review_on=FRIDAY,
    )


@pytest.fixture
def risk(lead, details):
    return risks.register_risk(actor=lead, **details)


def trial(risk, actor, **overrides):
    data = dict(
        expected_revision=risk.revision,
        changes=TRIAL,
        decision="continue",
        next_review_on=FRIDAY + timedelta(weeks=2),
    )
    return risks.review_risk(actor=actor, risk=risk, **{**data, **overrides})


def retire(risk, actor):
    return risks.review_risk(
        actor=actor,
        risk=risk,
        expected_revision=risk.revision,
        changes="Two couriers now share Friday pickups.",
        decision="retire",
        reason=REASON,
    )


@pytest.fixture
def capa(lead):
    return capa_services.raise_capa(
        actor=lead, title="Back up the route", problem="One courier.", origin=CapaOrigin.PREVENTIVE
    )


def reclassify(lead, capa):
    return capa_services.update_details(
        actor=lead,
        capa=capa,
        expected_revision=capa.revision,
        title=capa.title,
        problem=capa.problem,
        origin=CapaOrigin.OTHER,
        reason="The initiating issue was reclassified.",
    )


def test_trial_and_retirement_keep_both_reviews_and_their_audits(risk, lead, tech, admin, agent):
    assert (risk.review_on, risk.revision) == (FRIDAY, 1)
    changed = trial(risk, tech)
    assert (changed.review_on, changed.revision) == (FRIDAY + timedelta(weeks=2), 2)
    retired = retire(changed, admin)
    assert retired.review_on is None and retired.revision == 3
    last, first = retired.reviews.all()
    assert first.changes == TRIAL and first.reviewed_by == tech
    assert last.reason == REASON and last.reviewed_by == admin
    assert last.next_review_on is None and first.reviewed_at <= last.reviewed_at
    assert not Capa.objects.exists() and not CapaAction.objects.exists()
    assert list(
        AuditEvent.objects.filter(object_type="nonconformance.servicerisk").values_list(
            "actor_id", "action", "reason"
        )
    ) == [
        (lead.pk, "service_risk.registered", ""),
        (tech.pk, "service_risk.reviewed", TRIAL),
        (admin.pk, "service_risk.retired", REASON),
    ]
    record = history.read_history(agent, risks.FAMILY, risk.pk)
    assert not record.incomplete
    assert [r.number for r in record.revisions] == [1, 2, 3]
    assert any(c.field == "What changed" and c.after == TRIAL for c in record.compare(1, 2))
    with pytest.raises(ValidationError, match="retired"):
        trial(retired, lead)
    with pytest.raises(ValidationError, match="changed"):
        retire(risk, tech)
    assert retired.reviews.count() == 2


def test_current_permissions_and_owner_roles(
    details, risk, tech, lead, agent, portal, no_role, make_user
):
    for user in (tech, agent, portal, no_role):
        with pytest.raises(PermissionDenied):
            risks.register_risk(actor=user, **details)
    for user in (
        portal,
        no_role,
        system_account(),
        make_user("former", "technical", is_active=False),
    ):
        with pytest.raises(PermissionDenied):
            risks.staff_risks(user)
        with pytest.raises(ValidationError, match="active staff"):
            risks.register_risk(actor=lead, **{**details, "owner": user})
        with pytest.raises(PermissionDenied):
            trial(risk, user)
    with pytest.raises(PermissionDenied):
        trial(risk, agent)
    rows = risks.staff_risks(tech)
    tech.groups.clear()
    assert not rows.exists()
    with pytest.raises(PermissionDenied):
        trial(risk, tech)
    with pytest.raises(ValidationError, match="active staff"):
        risks.register_risk(actor=lead, **details)
    assert retire(risk, lead).review_on is None
    lead.groups.clear()
    with pytest.raises(PermissionDenied):
        risks.register_risk(actor=lead, **details)


def test_module_off_blocks_direct_writes_and_delayed_reads(module_on, lead, risk, details):
    rows = risks.staff_risks(lead)
    module_on.is_enabled = False
    module_on.save()
    assert not rows.exists()
    with pytest.raises(Http404):
        risks.register_risk(actor=lead, **details)
    with pytest.raises(Http404):
        trial(risk, lead)
    with pytest.raises(Http404):
        history.read_history(lead, risks.FAMILY, risk.pk)
    assert not risk.reviews.exists()


def test_refuse_incomplete_or_conflicting_choices(risk, lead, tech, details):
    for invalid in (
        {"description": " "},
        {"action": ""},
        {"first_review_on": None},
        {"owner": None},
    ):
        with pytest.raises(ValidationError):
            risks.register_risk(actor=lead, **{**details, **invalid})
    for invalid in (
        {"decision": "unknown"},
        {"changes": " "},
        {"next_review_on": None},
        {"reason": "Not retiring"},
        {"decision": "retire", "reason": REASON},
        {"decision": "retire", "reason": " ", "next_review_on": None},
        {"expected_revision": True},
        {"expected_revision": 0},
    ):
        with pytest.raises(ValidationError):
            trial(risk, tech, **invalid)
    assert not risk.reviews.exists()


def test_only_link_preventive_capa_at_time_of_each_save(client, lead, tech, details, capa):
    risk = risks.register_risk(actor=lead, **details, capa=capa)
    reviewed = trial(risk, tech, capa=capa)
    reclassify(lead, capa)
    with pytest.raises(ValidationError, match="preventive CAPA"):
        risks.register_risk(actor=lead, **details, capa=capa)
    with pytest.raises(ValidationError, match="preventive CAPA"):
        trial(reviewed, tech, capa=capa)
    retired = retire(reviewed, lead)
    client.force_login(tech)
    page = client.get(reverse("nonconformance:risk-detail", args=[risk.pk]))
    link = reverse("nonconformance:capa-detail", args=[capa.pk])
    assert page.text.count(f'href="{link}"') == 2
    assert retired.capa == capa and retired.reviews.get(number=1).capa == capa
    assert not history.read_history(tech, risks.FAMILY, risk.pk).incomplete
    assert Capa.objects.count() == 1 and not CapaAction.objects.exists()


def test_missing_audit_rolls_back_assignment_and_review(monkeypatch, lead, details, risk):
    monkeypatch.setattr(risks, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="No change event"):
        risks.register_risk(actor=lead, **details)
    with pytest.raises(RuntimeError, match="No change event"):
        trial(risk, lead)
    assert ServiceRisk.objects.count() == 1
    assert not ServiceRiskReview.objects.exists()
    assert RecordRevision.objects.filter(family=risks.FAMILY).count() == 1


def test_database_guards_details_order_decision_and_retirement(risk, lead, capa):
    reclassify(lead, capa)
    fields = dict(risk=risk, reviewed_by=lead, number=1, changes=TRIAL, next_review_on=FRIDAY)
    for invalid in (
        {"number": 2},
        {"reason": REASON},
        {"next_review_on": None},
        {"capa": capa},
        {"changes": "\t"},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            ServiceRiskReview.objects.create(**{**fields, **invalid})
    retire(risk, lead)
    with pytest.raises(DatabaseError, match="active risk"), transaction.atomic():
        ServiceRiskReview.objects.create(**{**fields, "number": 2})
    with pytest.raises(DatabaseError), transaction.atomic():
        ServiceRisk.objects.update(owner=lead)
    with pytest.raises(DatabaseError), transaction.atomic():
        ServiceRiskReview.objects.update(changes="Replacement")
    with pytest.raises(DatabaseError), transaction.atomic():
        ServiceRiskReview.objects.all().delete()
    with pytest.raises(IrreversibleError, match="Service risks"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("nonconformance", "0019_equipment_link")])


@pytest.mark.django_db(transaction=True)
def test_simultaneous_reviews_use_latest_committed_date(risk, tech, lead):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            trial(risk, tech)
            waiting, pid = background(pool, lambda: retire(risk, lead))
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="changed"):
            waiting.result(timeout=15)
    assert risk.reviews.get().changes == TRIAL
    assert RecordRevision.objects.filter(family=risks.FAMILY).count() == 2


@pytest.mark.django_db(transaction=True)
def test_recheck_origin_after_concurrent_capa_change(lead, tech, risk, capa):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            reclassify(lead, capa)
            waiting, pid = background(pool, lambda: trial(risk, tech, capa=capa))
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="preventive CAPA"):
            waiting.result(timeout=15)
    assert not risk.reviews.exists()
