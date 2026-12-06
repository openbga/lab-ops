"""The two seed outcomes as stored in the reception finding and its signed copies."""

import pytest

from accounts.models import User
from clients.models import Client
from core import modules
from core.models import LabModule
from internal_audits.models import Audit
from internal_audits.tests.test_review_audits_round1_upgrade import previous_demo as previous_demo
from internal_audits.tests.test_review_audits_round1_upgrade import run_seed as run_seed
from internal_audits.tests.test_review_examined_round1_seed import audit_records
from internal_audits.tests.test_review_examined_round1_seed import seed as seed
from internal_audits.tests.test_review_examined_round3_seed import (
    ACCESSION,
    local_entry,
    reception,
    signed_facts,
)
from links.models import ExternalRecordLink, ExternalSystem
from links.services import add_link, update_system

pytestmark = pytest.mark.django_db


def reception_evidence(audit):
    finding = audit.findings.get(statement__startswith="Specimen labels")
    texts = [finding.evidence]
    for facts in signed_facts(audit):
        (evidence,) = [
            row["evidence"] for row in facts["findings"] if row["statement"] == finding.statement
        ]
        texts.append(evidence)
    return texts


@pytest.mark.parametrize("outcome", ["created", "existing", "inactive"])
def test_both_runs_agree_on_the_example_link_and_finding(previous_demo, run_seed, sup, outcome):
    system = ExternalSystem.objects.get(key="lis")
    if outcome == "existing":
        local = local_entry(sup, system=system, record_type="accession")
    elif outcome == "inactive":
        update_system(
            actor=User.objects.get(username="demo_admin"),
            system_id=system.pk,
            expected_revision=system.revision,
            is_active=False,
            reason="Synthetic system retired.",
        )
    links = ExternalRecordLink.objects.filter(
        system=system, record_type="accession", identifier_scheme="", identifier=ACCESSION
    )
    for run in range(2):
        run_seed()
        assert Audit.objects.count() == 4
        audit = reception()
        listed = audit.examined.filter(kind="record")
        texts = reception_evidence(audit)
        assert len(set(texts)) == 1
        if outcome == "created":
            assert listed.get().link_id == links.get().pk
            assert ACCESSION in texts[0]
        else:
            assert not listed.exists()
            assert "two" in texts[0].lower() and "ten" in texts[0].lower()
            assert ACCESSION not in texts[0]
            if outcome == "existing":
                assert links.get().pk == local.pk
            else:
                assert not links.exists()
        current = (audit_records(), list(links.values()), texts)
        if run == 0:
            first = current
        else:
            assert current == first


def test_listing_the_example_does_not_sign_a_second_independently_entered_accession(seed, sup):
    # Prepare the demo desk without either audit or nonconformance examples. This lets the
    # laboratory enter its own 301 before the reception audit is seeded for the first time.
    for key in ("internal_audits", "nonconformance"):
        LabModule.objects.create(key=key, is_enabled=False, revision=1)
    seed()
    assert not Audit.objects.exists()
    system = ExternalSystem.objects.get(key="lis")
    local, created = add_link(
        actor=sup,
        client_id=Client.objects.get(account_number="EXCLIN").pk,
        system=system,
        record_type="accession",
        identifier="ACC-TEST-000301",
        display_label="Separate intake accession",
    )
    assert created
    modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key="internal_audits",
        enabled=True,
        expected_revision=1,
        reason="Start the example audits.",
    )
    seen = []
    for _ in range(2):
        seed()
        audit = reception()
        (examined,) = audit.examined.filter(kind="record")
        assert examined.link.identifier == ACCESSION
        assert examined.link_id != local.link_id
        texts = reception_evidence(audit)
        assert all(ACCESSION in text for text in texts)
        seen.append(texts)
    assert seen[0] == seen[1]
    assert all(local.link.identifier not in text for text in seen[0]), (
        f"Only {ACCESSION} was listed. Finding, report and acknowledgement: {seen[0]}"
    )
