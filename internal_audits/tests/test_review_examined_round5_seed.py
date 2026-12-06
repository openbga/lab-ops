"""Record references in the example audit pages, signed reports and acknowledgement."""

import json

import pytest

from core import signoffs
from core.models import LabModule, SignOff
from desk.models import ServiceRequest
from documents import services as document_services
from documents.models import Document
from internal_audits.models import Audit, ExaminedRecord, FindingLink
from internal_audits.tests.test_pages import main, url
from internal_audits.tests.test_review_audits_round1_upgrade import previous_demo as previous_demo
from internal_audits.tests.test_review_audits_round1_upgrade import run_seed as run_seed
from internal_audits.tests.test_review_examined_round1_seed import seed as seed
from internal_audits.tests.test_review_examined_round3_seed import ACCESSION, reception
from internal_audits.tests.test_review_examined_round4_seed import reception_evidence
from links.services import quality_reference
from nonconformance import capa_services
from nonconformance import services as nc_services
from nonconformance.models import Capa, Nonconformance

pytestmark = pytest.mark.django_db

COMPLAINT = "Complaint handling and client communication"
LABELLING = "Specimen labels printed with the wrong collection time"


def detail(client, audit):
    response = client.get(url("detail", audit.pk))
    assert response.status_code == 200
    return main(response)


def signed_records(audit):
    facts = {}
    for meaning, pk in [
        ("approved", audit.report_sign_off_id),
        ("acknowledged", audit.acknowledgement_sign_off_id),
    ]:
        if pk is not None:
            receipt = SignOff.objects.get(pk=pk)
            assert receipt.meaning == meaning and signoffs.intact(receipt)
            facts[meaning] = signoffs.signed(receipt)["record"]
    return facts


# Adopted (round 5) as a documented boundary of the demonstration seed (docs/architecture.md,
# internal audits): it is written for the demonstration's database, which reset_demo empties before
# seeding; its example text and the two findings' answers (found by title) can name records people
# entered first. Only what it lists as examined is taken by identity.
BOUNDARY = pytest.mark.xfail(
    strict=True, reason="Documented boundary: the demonstration seed's example text and answers"
)


@pytest.mark.parametrize("already_entered", [False, True], ids=["created", "skipped"])
def test_only_the_accession_created_in_this_run_is_named(seed, client, sup, lis, already_entered):
    if already_entered:
        _, created = quality_reference(
            sup,
            system=lis,
            record_type="accession",
            identifier=ACCESSION,
            display_label="Separate synthetic intake record",
        )
        assert created
    expected = (
        "Two of the ten accessions sampled."
        if already_entered
        else f"Two of the ten accessions sampled, {ACCESSION} among them."
    )
    client.force_login(sup)
    for _ in range(2):
        seed()
        audit = reception()
        assert reception_evidence(audit) == [expected] * 3
        assert expected in detail(client, audit)
        assert audit.examined.filter(kind="record", link__identifier=ACCESSION).exists() == (
            not already_entered
        )
        for example in Audit.objects.all():
            text = detail(client, example)
            receipts = signed_records(example)
            assert "ACC-TEST-000301" not in text and "ACC-TEST-000301" not in json.dumps(receipts)
            if already_entered or example.pk != audit.pk:
                assert ACCESSION not in text and ACCESSION not in json.dumps(receipts)


@BOUNDARY
def test_signed_summaries_only_credit_quality_records_that_exist(seed, client, sup):
    LabModule.objects.create(key="nonconformance", revision=1, is_enabled=False)
    seed()
    seed()
    assert not Nonconformance.objects.exists() and not Capa.objects.exists()
    assert not FindingLink.objects.exists()
    client.force_login(sup)
    unsupported = []
    for audit, claim in [
        (reception(), "the labelling nonconformance already addresses"),
        (Audit.objects.get(title=COMPLAINT), "the courier CAPA already covers the cause"),
    ]:
        receipts = signed_records(audit)
        assert "approved" in receipts
        assert audit.summary in detail(client, audit)
        for meaning, facts in receipts.items():
            assert facts["report"]["summary"] == audit.summary
            if claim in audit.summary:
                unsupported.append((audit.title, meaning, claim))
    assert not unsupported, f"Reports credit absent quality records: {unsupported}"


@BOUNDARY
def test_only_seeded_quality_records_are_shown_as_answering_findings(seed, client, sup):
    LabModule.objects.create(key="nonconformance", revision=1, is_enabled=True)
    nc = nc_services.raise_nonconformance(
        actor=sup,
        title=LABELLING,
        description="Separate synthetic run at a different bench.",
        source="equipment",
        severity="minor",
    )
    capa = capa_services.raise_capa(
        actor=sup,
        title="Replace the autoclave door seal",
        problem="The door seal failed the maintenance check.",
        origin="preventive",
    )
    seed()
    seed()
    assert list(Nonconformance.objects.all()) == [nc] and list(Capa.objects.all()) == [capa]
    client.force_login(sup)
    claimed = []
    for audit, record, field in [
        (reception(), nc, "nonconformance"),
        (Audit.objects.get(title=COMPLAINT), capa, "capa"),
    ]:
        finding = audit.findings.get(needs_action=True)
        linked = finding.links.filter(removed_at=None, **{field: record}).exists()
        displayed = record.number in detail(client, audit)
        if linked or displayed:
            claimed.append((audit.title, record.number, displayed, finding.closed_at is not None))
    assert not claimed, f"Independent answers (audit, number, displayed, finding closed): {claimed}"


@BOUNDARY
def test_only_documents_from_this_run_are_named_as_audited(seed, docs_on, team, sup, client):
    # These locally assigned numbers have different meanings and no issued versions.
    numbers = ("SOP-REC-001", "SOP-REC-004", "SOP-CS-002", "SOP-CS-005", "SOP-EQ-003", "SOP-QA-001")
    for index, number in enumerate(numbers, start=1):
        document_services.create_document(
            actor=sup,
            number=number,
            title=f"Local draft on packing supplies {index}",
            owner_team=team,
            doc_type="procedure",
        )
    seed()
    seed()
    assert Document.objects.filter(number__in=numbers, versions__isnull=True).count() == len(
        numbers
    )
    assert not ExaminedRecord.objects.filter(document__number__in=numbers).exists()
    client.force_login(sup)
    assert Audit.objects.count() == 4
    assert SignOff.objects.filter(record_type="internal_audits.audit").count() == 3
    cited = {}
    for audit in Audit.objects.all():
        sources = {"audit page": detail(client, audit)}
        sources.update({kind: json.dumps(facts) for kind, facts in signed_records(audit).items()})
        for source, text in sources.items():
            if matches := [number for number in numbers if number in text]:
                cited[audit.title, source] = matches
    assert not cited, f"Local draft procedures named in the example audits: {cited}"


def test_earlier_desk_tickets_and_examined_document_examples_stay_out_of_the_text(
    previous_demo, run_seed, sup, client
):
    tickets = list(ServiceRequest.objects.values_list("number", flat=True))
    documents = ["FRM-SR-004", "SOP-CHEM-012"]
    assert tickets and Document.objects.filter(number__in=documents).count() == 2
    client.force_login(sup)
    for _ in range(2):
        run_seed()
        assert not ExaminedRecord.objects.filter(kind__in=["ticket", "document"]).exists()
        for audit in Audit.objects.all():
            page = detail(client, audit)
            receipts = json.dumps(signed_records(audit))
            assert not [
                number for number in tickets + documents if number in page or number in receipts
            ]
