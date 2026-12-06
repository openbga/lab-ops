"""The examined records and file produced by the public demonstration command."""

from datetime import UTC, datetime
from hashlib import sha256
from io import StringIO

import pytest
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.utils import timezone

from core import modules, signoffs
from core.models import AuditEvent, Lab, LabModule, SignOff
from desk import services as desk_services
from desk.story import LEAD, REVIEW_CAPABILITY
from internal_audits.models import Audit, AuditFile, AuditFileBlob, AuditStatus, ExaminedRecord
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db


@pytest.fixture
def seed(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "Synthetic lab reference 40276")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "Separate synthetic reference 83914")
    # The synthetic story starts on the same day in every calendar.
    monkeypatch.setattr(timezone, "now", lambda: datetime(2026, 12, 6, 15, 0, tzinfo=UTC))

    def run():
        call_command("seed_demo", stdout=StringIO(), stderr=StringIO(), verbosity=0)

    return run


def audit_records():
    return [
        list(query.order_by("pk").values())
        for query in (
            Audit.objects.all(),
            ExaminedRecord.objects.all(),
            AuditFile.objects.all(),
            AuditFileBlob.objects.all(),
            SignOff.objects.filter(record_type="internal_audits.audit"),
            AuditEvent.objects.filter(action__startswith="internal_audit."),
        )
    ]


def test_fresh_and_repeated_seed_preserve_examined_examples_and_signed_reports(seed):
    assert not Lab.objects.exists()
    assert not Audit.objects.exists()
    seed()

    assert sorted(Audit.objects.values_list("status", flat=True)) == sorted(AuditStatus.values)
    rows = ExaminedRecord.objects.all()
    assert rows.count() == 4
    assert set(
        rows.filter(kind="document").values_list(
            "audit__status", "document__number", "version__label"
        )
    ) == {
        (AuditStatus.CLOSED, "FRM-SR-004", "1"),
        (AuditStatus.IN_PROGRESS, "SOP-CHEM-012", "1"),
    }
    accession = rows.get(kind="record")
    assert accession.audit.status == AuditStatus.CLOSED
    assert (accession.link.record_type, accession.link.identifier) == (
        "accession",
        # Adopted (round 1), adapted in round 2: an accession no other seed links.
        "ACC-TEST-000307",
    )
    # Adopted (round 1), adapted: the seed lists the story's recollection ticket on the audit in
    # progress, raised before it was listed; the reported audit lists no ticket (no story ticket
    # is as old as its report).
    ticket = rows.get(kind="ticket")
    assert ticket.audit.status == AuditStatus.IN_PROGRESS
    assert not ticket.request.category.is_restricted
    assert ticket.request.created_at <= ticket.added_at
    reported = Audit.objects.get(status=AuditStatus.REPORTED)
    file = AuditFile.objects.get()
    assert file.audit.status == AuditStatus.IN_PROGRESS
    contents = bytes(file.blob.data)
    assert contents.startswith(b"%PDF-")
    assert (file.size, file.sha256) == (len(contents), sha256(contents).hexdigest())

    signatures = SignOff.objects.filter(record_type="internal_audits.audit")
    assert signatures.count() == 3
    for signature in signatures:
        assert signoffs.intact(signature)
        facts = signoffs.signed(signature)["record"]
        if signature.record_id == reported.pk:
            assert facts["examined"] == []
        else:
            assert signature.record_id == accession.audit_id
            assert [item["number"] for item in facts["examined"]] == ["", "FRM-SR-004"]
            assert facts["examined"][0]["record"]["identifier"] == accession.link.identifier

    before = audit_records()
    seed()
    assert audit_records() == before


@pytest.mark.parametrize("off", [("internal_audits",), ("nonconformance", "documents")])
def test_first_and_second_seed_respect_disabled_modules(seed, off):
    for key in off:
        LabModule.objects.create(key=key, revision=3, is_enabled=False)

    seed()
    if "internal_audits" in off:
        assert not Audit.objects.exists()
        assert not ExaminedRecord.objects.exists()
        assert not AuditFile.objects.exists()
    else:
        assert Audit.objects.count() == 4
        assert set(ExaminedRecord.objects.values_list("kind", flat=True)) == {"record", "ticket"}
        assert AuditFile.objects.get().audit.status == AuditStatus.IN_PROGRESS

    before = audit_records()
    seed()
    assert all(not modules.is_enabled(key) for key in off)
    assert set(LabModule.objects.filter(key__in=off).values_list("revision", flat=True)) == {3}
    assert audit_records() == before


def test_demo_report_only_examines_a_complaint_from_the_seed_story(seed, make_user):
    # An existing ticket tells the desk seed to preserve the local desk. Supply the usual
    # demonstration reviewer for the independent audit-review seed that also runs.
    supervisor = make_user(LEAD, "supervisor")
    supervisor.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=REVIEW_CAPABILITY)
    )
    group = RequestCategory.objects.create(key="local-group", name="Local tickets")
    category = RequestCategory.objects.create(
        parent=group, key="local-complaint", name="Local feedback", is_complaint=True
    )
    local = desk_services.create_request(
        actor=supervisor,
        category=category,
        subject="Locally entered synthetic complaint",
        first_entry_kind="note",
        first_entry_body="Created independently of the demonstration story.",
        channel="internal",
    )

    seed()
    # Adopted (round 1), adapted: no audit lists the local ticket, signed or not.
    assert not ExaminedRecord.objects.filter(request=local).exists()
    for signature in SignOff.objects.filter(record_type="internal_audits.audit"):
        examined = signoffs.signed(signature)["record"]["examined"]
        assert local.number not in [item["number"] for item in examined]


def test_demo_ticket_was_open_by_the_day_its_report_was_signed(seed):
    # The seed supplies the times on both records from one synthetic clock.
    # Adopted (round 1), adapted: the ticket is listed on the audit in progress, so it is checked
    # against the time it was listed; no signed report lists a ticket.
    seed()
    row = ExaminedRecord.objects.select_related("request", "audit").get(kind="ticket")
    assert row.audit.report_sign_off_id is None
    assert row.request.created_at <= row.added_at, (
        f"The demonstration listed {row.request.number} as examined at {row.added_at}, "
        f"but the ticket was first raised at {row.request.created_at}."
    )


def test_demo_report_only_examines_a_controlled_document_from_the_seed_story(seed, make_document):
    local = make_document(number="FRM-SR-004")
    assert local.title == "Synthetic procedure"

    seed()
    reception = Audit.objects.get(title="Specimen reception and labelling")
    signature = SignOff.objects.get(pk=reception.report_sign_off_id)
    examined = signoffs.signed(signature)["record"]["examined"]
    assert local.number not in [item["number"] for item in examined]


def test_demo_complaint_has_the_independent_review_described_in_the_signed_report(seed):
    # Adopted (round 1), adapted: the seed signs no ticket, and the note of the ticket it lists
    # claims no review the ticket has not had.
    seed()
    row = ExaminedRecord.objects.select_related("request", "audit").get(kind="ticket")
    assert row.audit.report_sign_off_id is None
    assert "review" not in row.note
