"""Seed inputs for optional records and the provenance of signed example evidence."""

import pytest
from django.db import transaction

from core import signoffs
from core.models import LabModule, SignOff
from internal_audits import seed as audit_seed
from internal_audits.models import Audit, AuditFile, ExaminedRecord
from internal_audits.tests.test_review_examined_round1_seed import audit_records
from internal_audits.tests.test_review_examined_round1_seed import seed as seed
from links.services import quality_reference

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("missing", [("documents",), ("requests",), ("documents", "requests")])
def test_seed_twice_with_optional_inputs_absent(seed, monkeypatch, missing):
    original = audit_seed.seed_records

    def without_optional_examples(context):
        for key in missing:
            context.created.pop(key, None)
        original(context)

    monkeypatch.setattr(audit_seed, "seed_records", without_optional_examples)
    seed()
    expected = {"record": 1}
    if "documents" not in missing:
        expected["document"] = 2
    if "requests" not in missing:
        expected["ticket"] = 1
    rows = ExaminedRecord.objects.all()
    assert {kind: rows.filter(kind=kind).count() for kind in expected} == expected
    assert rows.count() == sum(expected.values())
    assert Audit.objects.count() == 4 and AuditFile.objects.count() == 1
    first = audit_records()
    seed()
    assert audit_records() == first


@pytest.mark.parametrize("module", ["documents", "nonconformance"])
def test_each_optional_module_stays_off_across_both_runs(seed, module):
    switch = LabModule.objects.create(key=module, revision=3, is_enabled=False)
    seed()
    assert ExaminedRecord.objects.filter(kind="document").count() == (
        0 if module == "documents" else 2
    )
    running_ticket = ExaminedRecord.objects.get(kind="ticket")
    assert running_ticket.pk == running_ticket.audit.examined.order_by("added_at", "pk").last().pk
    assert running_ticket.request.created_at <= running_ticket.added_at
    assert AuditFile.objects.get(audit=running_ticket.audit).added_at <= running_ticket.added_at
    first = audit_records()
    seed()
    switch.refresh_from_db()
    assert not switch.is_enabled and switch.revision == 3
    assert audit_records() == first


def test_seed_does_not_attest_to_an_existing_independently_entered_accession(seed, lis, sup):
    # This local reference happens to use the example's natural key. All values are synthetic.
    # Disable the separate quality seed so this reference has just one possible new association.
    LabModule.objects.create(key="nonconformance", revision=3, is_enabled=False)
    with transaction.atomic():
        local, created = quality_reference(
            sup,
            system=lis,
            record_type="accession",
            identifier="ACC-TEST-000301",
            display_label="Independently entered synthetic accession",
        )
    assert created
    seed()
    reception = Audit.objects.get(title="Specimen reception and labelling")
    signatures = SignOff.objects.filter(
        pk__in=[reception.report_sign_off_id, reception.acknowledgement_sign_off_id]
    ).order_by("pk")
    assert signatures.count() == 2
    matches = [
        (receipt.meaning, entry["record"]["label"])
        for receipt in signatures
        for entry in signoffs.signed(receipt)["record"]["examined"]
        if entry["record"] and entry["record"]["label"] == local.display_label
    ]
    assert matches == [], f"Signatures named the pre-existing accession: {matches}"
