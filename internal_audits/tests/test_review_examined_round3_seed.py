"""The first audit seed in a demo that already has independently entered references."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import transaction

from core import signoffs
from core.models import SignOff
from desk.tests.test_review_assignment_lock_order_verify3 import _statement
from internal_audits.models import Audit
from internal_audits.tests.test_review_audits_round1_upgrade import previous_demo as previous_demo
from internal_audits.tests.test_review_audits_round1_upgrade import run_seed as run_seed
from links.models import ExternalSystem
from links.services import update_system
from nonconformance import services
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db(transaction=True)
ACCESSION = "ACC-TEST-000307"
LABEL = "Independent synthetic intake entry"


def local_entry(supervisor, **key):
    record = services.raise_nonconformance(
        actor=supervisor,
        title="Synthetic pairing check",
        description="Reviewed at intake.",
        source="equipment",
        severity="minor",
    )
    return services.link_record(
        actor=supervisor,
        nc=record,
        expected_revision=record.revision,
        display_label=LABEL,
        identifier=ACCESSION,
        role="reviewed",
        **key,
        reason="Track follow-up work.",
    ).link


def reception():
    return Audit.objects.get(title="Specimen reception and labelling")


def signed_facts(audit):
    receipts = SignOff.objects.filter(
        pk__in=[audit.report_sign_off_id, audit.acknowledgement_sign_off_id]
    ).order_by("pk")
    assert [receipt.meaning for receipt in receipts] == ["approved", "acknowledged"]
    assert all(signoffs.intact(receipt) for receipt in receipts)
    return [signoffs.signed(receipt)["record"] for receipt in receipts]


@pytest.mark.parametrize("difference", ["none", "type", "scheme", "system"])
def test_only_an_existing_link_with_the_full_example_key_is_skipped(
    previous_demo, run_seed, sup, difference
):
    system = ExternalSystem.objects.get(key="example-lims" if difference == "system" else "lis")
    local = local_entry(
        sup,
        system=system,
        record_type="order" if difference == "type" else "accession",
        identifier_scheme="Secondary register" if difference == "scheme" else "",
    )
    run_seed()
    audit = reception()
    listed = audit.examined.filter(kind="record")
    assert not listed.filter(link=local).exists()
    assert listed.count() == (0 if difference == "none" else 1)
    facts = signed_facts(audit)
    for signed in facts:
        records = [row["record"] for row in signed["examined"] if row["record"]]
        assert len(records) == listed.count()
        assert all(row["identifier"] == ACCESSION and row["label"] != LABEL for row in records)
    run_seed()
    assert signed_facts(reception()) == facts


@pytest.mark.parametrize("commit", [False, True], ids=["rollback", "commit"])
def test_seed_uses_the_outcome_of_an_earlier_accession_entry(previous_demo, run_seed, sup, commit):
    system = ExternalSystem.objects.get(key="lis")
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            local = local_entry(sup, system=system, record_type="accession")
            pid, seed = submit(pool, run_seed)
            assert wait_until_finished_or_blocked(pid, seed) == "blocked"
            waiting_for_system = "links_externalsystem" in _statement(pid)
            transaction.set_rollback(not commit)
        seed.result(timeout=45)
    audit = reception()
    listed = audit.examined.filter(kind="record")
    labels = [
        entry["record"]["label"]
        for facts in signed_facts(audit)
        for entry in facts["examined"]
        if entry["record"]
    ]
    if commit:
        assert (listed.filter(link_id=local.pk).exists(), labels) == (False, []), (
            f"Seed signed {labels} after waiting for the LIS row: {waiting_for_system}"
        )
    else:
        assert listed.get().link.identifier == ACCESSION
        assert labels == ["Sampled accession, label checked"] * 2


def test_a_skipped_accession_is_not_named_as_sampled_in_the_signed_finding(
    previous_demo, run_seed, sup
):
    local = local_entry(sup, system=ExternalSystem.objects.get(key="lis"), record_type="accession")
    run_seed()
    audit = reception()
    assert not audit.examined.filter(link=local).exists()
    cited = [
        finding["evidence"]
        for facts in signed_facts(audit)
        for finding in facts["findings"]
        if local.identifier in finding["evidence"]
    ]
    assert cited == [], f"Signed finding cites the accession the seed skipped: {cited}"


@pytest.mark.parametrize("commit", [False, True], ids=["rollback", "commit"])
def test_first_audit_seed_respects_the_result_of_an_in_progress_lis_retirement(
    previous_demo, run_seed, make_user, commit
):
    admin = make_user("example_lis_maintainer", "admin")
    system = ExternalSystem.objects.get(key="lis")
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            update_system(
                actor=admin,
                system_id=system.pk,
                expected_revision=system.revision,
                is_active=False,
                reason="Synthetic LIS retired.",
            )
            pid, seed = submit(pool, run_seed)
            assert wait_until_finished_or_blocked(pid, seed) == "blocked"
            transaction.set_rollback(not commit)
        error = seed.exception(timeout=45)
    if error is not None:
        assert not Audit.objects.exists()
        run_seed()
    assert Audit.objects.count() == 4
    assert reception().examined.filter(kind="record").count() == (0 if commit else 1)
    assert error is None, f"The first seed aborted and required a retry: {error}"
