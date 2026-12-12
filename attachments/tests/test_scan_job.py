"""A local, scripted scanner processes harmless office text and no operational files."""

from hashlib import sha256
from unittest.mock import MagicMock

import pytest
from django.apps import apps
from django.db.models import BinaryField
from django.utils import timezone

from attachments import clamd, scan_job, scan_sources, scanning
from attachments.inspection import inspect_bytes
from attachments.models import ScanReason, ScanRequest, ScanResult
from attachments.services import add_entry_with_files
from core.models import AuditEvent
from jobs import runner
from ticket_mail.models import HeldFile, HeldMessage, Receipt

PATH = "/tmp/example-scanner.sock"
FIRST = b"Contact the front desk"
SECOND = b"North entrance"
EVENT = "attachment.scan_completed"


def test_each_retained_file_has_a_scan_source():
    # Inspect the model fields without loading any uploads. A new stored binary
    # field should prompt a decision about the scanner on its access paths.
    expected = {
        field
        for model in apps.get_models()
        for field in model._meta.fields
        if isinstance(field, BinaryField)
    }
    sources = set()
    for name, path in scan_sources.BYTE_PATHS.items():
        model = apps.get_model(name)
        for field_name in path.split("__"):
            field = model._meta.get_field(field_name)
            model = field.related_model
        sources.add(field)
    assert sources == expected


@pytest.fixture
def daemon(monkeypatch, settings):
    settings.ATTACHMENT_SCANNER_SOCKET = PATH
    client = MagicMock()
    monkeypatch.setattr(clamd.socket, "socket", lambda *args: client)
    return client.__enter__.return_value


def test_stream_only_sends_framed_bytes_and_accepts_a_split_reply(daemon):
    data = FIRST * (clamd.CHUNK_BYTES // len(FIRST) + 2)
    daemon.recv.side_effect = [b"stream:", b" OK", b"\x00"]
    assert clamd.scan(data) is True
    daemon.connect.assert_called_once_with(PATH)
    first = data[: clamd.CHUNK_BYTES]
    second = data[clamd.CHUNK_BYTES :]
    assert [c.args[0] for c in daemon.sendall.call_args_list] == [
        b"zINSTREAM\x00",
        len(first).to_bytes(4, "big") + first,
        len(second).to_bytes(4, "big") + second,
        b"\x00" * 4,
    ]
    for call in daemon.settimeout.call_args_list:
        assert 0 < call.args[0] <= clamd.TIMEOUT_SECONDS


def test_a_detection_does_not_retain_scanner_detail(daemon, caplog):
    daemon.recv.side_effect = [b"stream: Exercise.", b"PrivateExample FOUND\x00"]
    assert clamd.scan(FIRST) is False
    assert "PrivateExample" not in caplog.text


@pytest.mark.parametrize(
    "reply",
    [
        b"",
        b"stream: OK",
        b"stream: OK\x00trailing data",
        b"stream: Example ERROR\x00",
        b"stream:  FOUND\x00",
        b"x" * clamd.MAX_RESPONSE,
        TimeoutError("example"),
    ],
)
def test_only_an_explicit_terminal_response_decides_a_scan(daemon, reply):
    daemon.recv.side_effect = [reply, b""]
    with pytest.raises(clamd.ScannerUnavailable) as exc:
        clamd.scan(FIRST)
    assert not str(exc.value)


def test_invalid_local_settings_never_start_an_exchange(daemon, settings):
    for value in ("", "example.sock", "https://scanner.invalid/", "/a\x00b"):
        settings.ATTACHMENT_SCANNER_SOCKET = value
        with pytest.raises(clamd.ScannerUnavailable):
            clamd.scan(FIRST)
    daemon.connect.assert_not_called()


@pytest.fixture
def earlier_files(agent, staff_request, settings):
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    ticket = staff_request()
    entry = add_entry_with_files(
        actor=agent,
        request=ticket,
        kind="reply",
        body="Synthetic reply",
        expected_revision=ticket.revision,
        files=[inspect_bytes("access.txt", FIRST)],
    )
    receipt = Receipt.objects.create(fingerprint="a" * 64, outcome="held")
    message = HeldMessage.objects.create(receipt=receipt, verified=False)
    held = HeldFile.objects.create(message=message, name="office-hours.txt", content=SECOND)
    return entry.attachments.get(), held


@pytest.mark.django_db
def test_job_backfills_earlier_files_and_commits_attributed_outcomes_once(
    earlier_files, settings, monkeypatch
):
    ticket_file, held = earlier_files
    seen = []

    def check(data):
        seen.append(data)
        return data == FIRST

    monkeypatch.setattr(clamd, "scan", check)
    assert scan_job.run(timezone.now()) == {}
    assert not ScanRequest.objects.exists()
    settings.ATTACHMENT_SCANNER_SOCKET = PATH
    assert not scanning.state(ticket_file).available
    result = runner.run(only=["scan_attachments"])[0]
    assert result.outcome == "succeeded"
    assert result.counts == {"files_clean": 1, "files_quarantined": 1, "files_pending": 0}
    assert scan_job.run(timezone.now())["files_clean"] == 0
    assert seen == [FIRST, SECOND]
    assert scanning.state(ticket_file).code == "clean"
    assert scanning.state(held).code == "quarantined"
    assert (
        ScanRequest.objects.get(source="ticket_mail.heldfile").sha256 == sha256(SECOND).hexdigest()
    )
    audit = AuditEvent.objects.filter(action=EVENT, object_type="attachments.scanrequest")
    ticket_scan = ScanRequest.objects.get(source="attachments.attachment")
    mail_scan = ScanRequest.objects.get(source="ticket_mail.heldfile")
    assert dict(audit.values_list("object_id", "after")) == {
        str(ticket_scan.pk): {"result": "clean"},
        str(mail_scan.pk): {"result": "detected"},
    }
    assert audit.filter(actor__isnull=False).count() == 2
    assert not scan_job._record(ScanRequest.objects.first(), ScanReason.DETECTED)
    assert audit.count() == 2
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    with pytest.raises(scanning.FileHeld):
        scanning.require_available(held, SECOND)


@pytest.mark.django_db
def test_inconclusive_reply_is_retryable_and_the_job_reports_failure(
    earlier_files, settings, monkeypatch, caplog
):
    settings.ATTACHMENT_SCANNER_SOCKET = PATH
    ticket_file, held = earlier_files

    def check(data):
        if data == FIRST:
            raise clamd.ScannerUnavailable
        return True

    monkeypatch.setattr(clamd, "scan", check)
    report = runner.run(only=["scan_attachments"])[0]
    assert report.outcome == "failed" and report.error == "ScannerUnavailable"
    assert not scanning.state(ticket_file).available
    assert scanning.state(held).available
    assert not any(value in caplog.text for value in (PATH, FIRST.decode(), "access.txt"))
    monkeypatch.setattr(clamd, "scan", lambda data: data == FIRST)
    assert scan_job.run(timezone.now())["files_clean"] == 1
    assert scanning.state(ticket_file).available
    assert ScanResult.objects.count() == AuditEvent.objects.filter(action=EVENT).count() == 2


@pytest.mark.django_db
def test_job_bounds_each_pass_and_never_clears_a_mismatched_file(
    earlier_files, settings, monkeypatch
):
    settings.ATTACHMENT_SCANNER_SOCKET = PATH
    monkeypatch.setattr(scan_job, "BATCH_SIZE", 1)
    monkeypatch.setattr(scan_job, "bytes_for", lambda *args: b"different")
    monkeypatch.setattr(clamd, "scan", lambda data: pytest.fail("Contents did not match"))
    assert scan_job.run(timezone.now())["files_quarantined"] == 1
    assert ScanResult.objects.get().reason == ScanReason.INTEGRITY
    assert scan_job.run(timezone.now())["files_quarantined"] == 1
    assert ScanResult.objects.count() == 2
    assert all(not scanning.state(file).available for file in earlier_files)


@pytest.mark.django_db
def test_outcome_rolls_back_if_the_event_cannot_be_written(earlier_files, settings, monkeypatch):
    settings.ATTACHMENT_SCANNER_SOCKET = PATH
    monkeypatch.setattr(clamd, "scan", lambda data: True)

    def unavailable(**kwargs):
        raise RuntimeError("Audit write unavailable")

    monkeypatch.setattr(scan_job, "record_event", unavailable)
    with pytest.raises(RuntimeError, match="Audit write unavailable"):
        scan_job.run(timezone.now())
    assert ScanRequest.objects.count() == 2
    assert not ScanResult.objects.exists()
    assert all(not scanning.state(file).available for file in earlier_files)
