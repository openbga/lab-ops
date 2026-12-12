"""Response dates and closure when the demonstration uses the laboratory's own classes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import override_settings
from django.utils import timezone

from core import signoffs
from core.models import SignOff
from internal_audits import services
from internal_audits.models import Audit, AuditStatus, Finding
from internal_audits.tests import test_review_audits_round2_seed as previous
from internal_audits.tests.test_review_audits_round1_upgrade import demo_snapshot
from nonconformance.seed import happened_at
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db
configure_classes = previous.configure_classes
previous_demo = previous.previous_demo
run_seed = previous.run_seed

PROMOTED = ("Observation", "Opportunity for improvement")


@pytest.mark.parametrize("quality_on", [True, False], ids=["quality-on", "quality-off"])
def test_each_findings_local_rule_controls_its_date_and_closure(
    configure_classes, run_seed, quality_on
):
    configure_classes("\n".join(PROMOTED), "Minor nonconformity")
    if not quality_on:
        previous.switch("nonconformance", False)
    run_seed()

    reception = Audit.objects.get(title="Specimen reception and labelling")
    complaint = Audit.objects.get(title="Complaint handling and client communication")
    label = reception.findings.get(finding_class="Minor nonconformity")
    log = reception.findings.get(finding_class="Observation")
    improvement = complaint.findings.get(finding_class="Opportunity for improvement")
    late = complaint.findings.get(finding_class="Minor nonconformity")
    assert not label.needs_action and label.closed_at
    assert log.needs_action and log.respond_by and log.closed_at is None
    assert improvement.needs_action and improvement.respond_by and improvement.closed_at is None
    assert reception.acknowledgement_sign_off_id and reception.status == AuditStatus.REPORTED
    assert not complaint.acknowledgement_sign_off_id and complaint.status == AuditStatus.REPORTED
    assert label.links.filter(nonconformance__isnull=False, removed_at=None).exists() == quality_on
    assert late.links.filter(capa__isnull=False, removed_at=None).exists() == quality_on
    assert not log.links.exists() and not improvement.links.exists()
    if quality_on:
        assert label.links.get().nonconformance.title == (
            "Specimen labels printed with the wrong collection time"
        )
        assert late.links.get().capa.title == "Courier pickup changes reach the laboratory"

    for audit in (reception, complaint):
        dates = {f.finding_class: f.respond_by.isoformat() for f in audit.findings.all()}
        snapshots = [audit.report_sign_off_id]
        if audit.acknowledgement_sign_off_id:
            snapshots.append(audit.acknowledgement_sign_off_id)
        for signature_id in snapshots:
            signature = SignOff.objects.get(pk=signature_id)
            assert signoffs.intact(signature)
            entries = signoffs.signed(signature)["record"]["findings"]
            assert {item["class"]: item["respond_by"] for item in entries} == dates

    before = demo_snapshot()
    run_seed()
    assert demo_snapshot() == before


@override_settings(TIME_ZONE="America/New_York")
def test_seeded_action_response_dates_count_the_laboratorys_days(configure_classes, run_seed):
    configure_classes("\n".join(PROMOTED), "Minor nonconformity")
    instant = datetime(2026, 12, 5, 5, 20, tzinfo=UTC)

    def due_dates(zone):
        with transaction.atomic(), timezone.override(zone), happened_at(instant):
            run_seed()
            result = dict(
                Finding.objects.filter(finding_class__in=PROMOTED).values_list(
                    "finding_class", "respond_by"
                )
            )
            assert set(result) == set(PROMOTED) and all(result.values())
            transaction.set_rollback(True)
        return result

    at_the_laboratory = due_dates("America/New_York")
    another_active_zone = due_dates("Pacific/Honolulu")
    assert another_active_zone == at_the_laboratory


@pytest.mark.django_db(transaction=True)
def test_first_undated_seed_finding_survives_a_committed_local_rule_change(
    configure_classes, run_seed, sup, monkeypatch
):
    # With an empty action list the reception label finding is skipped. Observation is the first
    # finding recorded; the seed has not already held the class lists for an earlier finding.
    configure_classes("", "Observation")
    record = services.record_finding

    def move_class():
        return services.save_settings(
            actor=sup,
            expected_revision=1,
            action_classes="Observation",
            other_classes="",
            reason="Apply the revised classification list.",
        )

    with ThreadPoolExecutor(1) as pool:
        update = None

        def record_first_finding(**values):
            nonlocal update
            if update is None:
                assert values["finding_class"] == "Observation"
                pid, update = submit(pool, move_class)
                wait_until_finished_or_blocked(pid, update)
            return record(**values)

        monkeypatch.setattr(services, "record_finding", record_first_finding)
        try:
            run_seed()
        except ValidationError:
            assert not Audit.objects.exists()
            raise
        finally:
            assert update is not None and update.result(timeout=15).revision == 2
            assert services.current_settings().action_classes == ["Observation"]

    assert Audit.objects.count() == 4
    assert not Finding.objects.filter(needs_action=True, respond_by__isnull=True).exists()
