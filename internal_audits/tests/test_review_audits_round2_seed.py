"""The first internal-audits seed on an existing demonstration with local choices."""

from collections import Counter

import pytest

from accounts.models import User
from core import modules, signoffs
from core.models import LabModule, SignOff
from internal_audits import services
from internal_audits.models import Audit, AuditSettings, AuditStatus, Finding, FindingLink
from internal_audits.tests import test_review_audits_round1_upgrade as earlier
from nonconformance import services as quality_services
from nonconformance.models import Capa, Nonconformance

pytestmark = pytest.mark.django_db
run_seed = earlier.run_seed
previous_demo = earlier.previous_demo


def switch(key, enabled):
    row = LabModule.objects.filter(key=key).first()
    return modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key=key,
        expected_revision=row.revision if row else 0,
        enabled=enabled,
        reason="Use this module configuration in the synthetic demonstration.",
    )


@pytest.fixture
def configure_classes(previous_demo):
    switch("internal_audits", True)
    supervisor = User.objects.get(username="demo_supervisor")

    def configure(action, other):
        return services.save_settings(
            actor=supervisor,
            expected_revision=services.current_settings().revision,
            action_classes=action,
            other_classes=other,
            reason="Apply the revised classification list.",
        )

    return configure


@pytest.mark.parametrize(
    ("action", "other", "expected", "links"),
    [
        ("Correction\nEscalation", "", {("Correction", True): 3}, 2),
        ("", "Suggestion\nConsideration", {("Suggestion", False): 2}, 0),
        (
            "Correction\nEscalation",
            "Suggestion\nConsideration",
            {("Correction", True): 3, ("Suggestion", False): 2},
            2,
        ),
        ("", "", {}, 0),
    ],
    ids=["action-only", "other-only", "both-lists", "lists-cleared-before-first-audit"],
)
def test_custom_seed_keeps_first_class_in_each_group_and_skips_an_empty_group(
    configure_classes, run_seed, action, other, expected, links
):
    if not action and not other:
        configure_classes("Retired local class", "")
    configure_classes(action, other)
    saved = AuditSettings.objects.values().get()

    run_seed()
    assert AuditSettings.objects.values().get() == saved
    assert Counter(Finding.objects.values_list("finding_class", "needs_action")) == expected
    assert set(Audit.objects.values_list("status", flat=True)) == set(AuditStatus.values)
    assert not Finding.objects.filter(needs_action=True, respond_by=None).exists()
    assert FindingLink.objects.filter(removed_at=None, opened_from_finding=False).count() == links
    signatures = SignOff.objects.filter(record_type="internal_audits.audit")
    assert signatures.count() == 3 and all(signoffs.intact(item) for item in signatures)

    before_repeat = earlier.demo_snapshot()
    run_seed()
    assert earlier.demo_snapshot() == before_repeat


@pytest.mark.parametrize("name", ["Observation", "Opportunity for improvement"])
def test_a_usual_example_class_can_require_action_under_the_local_rule(
    configure_classes, run_seed, name
):
    configure_classes(f"Correction\n{name}", "Suggestion")

    run_seed()
    assert Audit.objects.count() == 4
    saved = Finding.objects.get(finding_class=name)
    assert saved.needs_action and saved.respond_by is not None
    assert saved.closed_at is None or saved.links.filter(removed_at=None).exists()


@pytest.mark.parametrize(
    ("action", "other", "expected"),
    [
        ("1:Correction", "Advice", {("1:Correction", True): 3, ("Advice", False): 2}),
        (
            "Correction",
            "0:Advice\nAdvice",
            {("Correction", True): 3, ("0:Advice", False): 2},
        ),
    ],
    ids=["prefixed-action-name", "prefixed-other-name-with-plain-alias"],
)
def test_local_class_with_a_number_prefix_is_recorded_exactly_as_chosen(
    configure_classes, run_seed, action, other, expected
):
    configure_classes(action, other)
    run_seed()

    reports = Audit.objects.filter(report_sign_off_id__isnull=False)
    assert reports.count() == 2
    for audit in reports:
        signature = SignOff.objects.get(pk=audit.report_sign_off_id)
        assert signoffs.intact(signature)
        signed = signoffs.signed(signature)["record"]["findings"]
        assert Counter((item["class"], item["needs_action"]) for item in signed) == Counter(
            audit.findings.values_list("finding_class", "needs_action")
        )
    assert Counter(Finding.objects.values_list("finding_class", "needs_action")) == expected


def test_a_disabled_audit_module_defers_its_first_seed_until_enabled(configure_classes, run_seed):
    configure_classes("Correction", "Suggestion")
    disabled = switch("internal_audits", False)
    saved = earlier.demo_snapshot()
    run_seed()

    assert LabModule.objects.get(key="internal_audits").revision == disabled.revision
    assert earlier.demo_snapshot() == saved
    assert not Audit.objects.exists()
    switch("internal_audits", True)
    run_seed()
    assert Audit.objects.count() == 4
    assert Finding.objects.count() == 5


def test_quality_switch_off_preserves_the_old_demo_records_and_defers_needed_closures(
    previous_demo, run_seed
):
    def quality_records():
        return (
            list(Nonconformance.objects.order_by("pk").values()),
            list(Capa.objects.order_by("pk").values()),
        )

    before = quality_records()
    disabled = switch("nonconformance", False)
    run_seed()

    assert quality_records() == before
    assert LabModule.objects.get(key="nonconformance").revision == disabled.revision
    assert not FindingLink.objects.exists()
    reception = Audit.objects.get(title="Specimen reception and labelling")
    assert reception.acknowledgement_sign_off_id and reception.status == AuditStatus.REPORTED
    assert reception.findings.get(needs_action=True).closed_at is None
    assert reception.findings.get(needs_action=False).closed_at is not None
    assert Finding.objects.filter(needs_action=True, closed_at__isnull=False).count() == 0
    audits = earlier.demo_snapshot()
    switch("nonconformance", True)
    run_seed()
    assert earlier.demo_snapshot() == audits


def test_reception_example_closes_with_no_action_required_when_old_record_was_renamed(
    configure_classes, run_seed
):
    configure_classes("", "Minor nonconformity\nObservation")
    supervisor = User.objects.get(username="demo_supervisor")
    record = Nonconformance.objects.get(
        title="Specimen labels printed with the wrong collection time"
    )
    quality_services.reopen(
        actor=supervisor,
        nc=record,
        expected_revision=record.revision,
        reason="Clarify the title in the synthetic example.",
    )
    record.refresh_from_db()
    quality_services.update_details(
        actor=supervisor,
        nc=record,
        expected_revision=record.revision,
        title="Collection-time mismatch on example labels",
        description=record.description,
        source=record.source,
        severity=record.severity,
        area=record.area,
        reason="Use the laboratory wording.",
    )

    run_seed()
    reception = Audit.objects.get(title="Specimen reception and labelling")
    assert reception.acknowledgement_sign_off_id
    assert reception.findings.count() == 2
    assert not reception.findings.filter(needs_action=True).exists()
    assert not FindingLink.objects.filter(finding__audit=reception).exists()
    assert reception.status == AuditStatus.CLOSED
