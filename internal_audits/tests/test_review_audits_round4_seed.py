"""The first demonstration seed when a supervisor edits the lists or the laboratory day turns."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import transaction
from django.test import override_settings
from django.utils import timezone

from core import signoffs
from core.models import SignOff
from desk.tests.test_review_assignment_lock_order_verify3 import _statement
from internal_audits import services
from internal_audits.models import Audit
from internal_audits.tests import test_review_audits_round2_seed as previous
from nonconformance.seed import happened_at
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

configure_classes = previous.configure_classes
previous_demo = previous.previous_demo
run_seed = previous.run_seed

RECEPTION = "Specimen reception and labelling"
COMPLAINT = "Complaint handling and client communication"
EQUIPMENT = "Equipment records in the technical area"
DOCUMENTS = "Document control and records"


def move_observation(supervisor):
    return services.save_settings(
        actor=supervisor,
        expected_revision=1,
        action_classes="Corrective review\nObservation",
        other_classes="Improvement",
        reason="Apply the revised classification list.",
    )


def check_saved_rule(needs_action):
    audit = Audit.objects.get(title=RECEPTION)
    observation = audit.findings.get(finding_class="Observation")
    assert observation.needs_action is needs_action
    assert (observation.respond_by is not None) is needs_action
    assert (observation.closed_at is None) is needs_action
    for pk in [audit.report_sign_off_id, audit.acknowledgement_sign_off_id]:
        signature = SignOff.objects.get(pk=pk)
        assert signoffs.intact(signature)
        entries = signoffs.signed(signature)["record"]["findings"]
        (saved,) = (entry for entry in entries if entry["class"] == "Observation")
        assert saved["needs_action"] is needs_action
        assert saved["respond_by"] == (
            observation.respond_by.isoformat() if observation.respond_by else ""
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_seed_reads_the_result_of_an_earlier_unfinished_settings_save(
    run_seed, configure_classes, sup2, commit
):
    configure_classes("Corrective review", "Observation\nImprovement")
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            move_observation(sup2)
            pid, seed = submit(pool, run_seed)
            assert wait_until_finished_or_blocked(pid, seed) == "blocked"
            assert "internal_audits_auditsettings" in _statement(pid)
            transaction.set_rollback(not commit)
        seed.result(timeout=45)

    assert services.current_settings().revision == (2 if commit else 1)
    check_saved_rule(needs_action=commit)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_later_class_save_waits_for_the_seed_and_a_retry_reads_the_saved_rule(
    run_seed, configure_classes, sup2, commit
):
    configure_classes("Corrective review", "Observation\nImprovement")
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            run_seed()
            check_saved_rule(needs_action=False)
            pid, edit = submit(pool, lambda: move_observation(sup2))
            assert wait_until_finished_or_blocked(pid, edit) == "blocked"
            assert "internal_audits_auditsettings" in _statement(pid)
            transaction.set_rollback(not commit)
        assert edit.result(timeout=15).revision == 2

    assert Audit.objects.count() == (4 if commit else 0)
    run_seed()
    assert Audit.objects.count() == 4
    check_saved_rule(needs_action=not commit)


@pytest.mark.django_db
@override_settings(TIME_ZONE="America/New_York")
def test_plan_and_response_dates_follow_laboratory_midnight_in_the_seed(
    run_seed, configure_classes
):
    configure_classes("Minor nonconformity\nObservation\nOpportunity for improvement", "Advisory")
    laboratory = ZoneInfo("America/New_York")
    # At the reception example's historical clock, its two findings straddle local midnight.
    # Adapted (what was examined): the accession it lists as examined takes 10 minutes of that
    # clock before the findings; the documents were seeded by the earlier run (previous_demo), so
    # this run lists none of them (the seed lists only documents it created).
    instant = datetime(2026, 12, 5, 1, 22, tzinfo=UTC)
    with timezone.override("Pacific/Auckland"), happened_at(instant):
        run_seed()
    as_of = instant.astimezone(laboratory).date()
    for title, days in ((RECEPTION, 3), (COMPLAINT, 4), (EQUIPMENT, 7), (DOCUMENTS, 30)):
        audit = Audit.objects.get(title=title)
        assert audit.planned_from == audit.created_at.astimezone(laboratory).date() + timedelta(
            days=days
        )

    reception = Audit.objects.get(title=RECEPTION)
    label = reception.findings.get(finding_class="Minor nonconformity")
    log = reception.findings.get(finding_class="Observation")
    label_day = label.recorded_at.astimezone(laboratory).date()
    log_day = log.recorded_at.astimezone(laboratory).date()
    assert log_day == label_day + timedelta(days=1)
    assert label.respond_by == label_day + timedelta(days=30)
    assert log.respond_by == log_day + timedelta(days=30)
    complaint = Audit.objects.get(title=COMPLAINT)
    late = complaint.findings.get(finding_class="Minor nonconformity")
    improvement = complaint.findings.get(finding_class="Opportunity for improvement")
    # Two weeks from the laboratory's day it was recorded on, which has passed by the seed's day:
    # the demonstration's one response past its date.
    assert late.respond_by == late.recorded_at.astimezone(laboratory).date() + timedelta(days=14)
    assert late.respond_by < as_of and late.closed_at is None
    assert improvement.respond_by == (
        improvement.recorded_at.astimezone(laboratory).date() + timedelta(days=30)
    )
    equipment = Audit.objects.get(title=EQUIPMENT)
    assert equipment.findings.get().respond_by == as_of + timedelta(days=30)
