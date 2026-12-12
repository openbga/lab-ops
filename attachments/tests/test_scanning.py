"""Scan history is independent of the immutable file and its signed metadata."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier

import pytest
from django.apps import apps
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.template import Context, Template

from attachments import scanning
from attachments.inspection import inspect_bytes
from attachments.models import Attachment, ScanRequest, ScanResult
from attachments.services import add_entry_with_files
from ticket_mail.models import HeldFile, HeldMessage, Receipt

pytestmark = pytest.mark.django_db
DATA = b"Ordinary text"
SOCKET = "/tmp/example-scanner.sock"


@pytest.fixture
def file(agent, staff_request, settings):
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    ticket = staff_request()
    entry = add_entry_with_files(
        actor=agent,
        request=ticket,
        expected_revision=ticket.revision,
        kind="reply",
        body="Synthetic entry",
        files=[inspect_bytes("plain.txt", DATA)],
    )
    return Attachment.objects.get(entry=entry)


def test_recheck_at_release_including_before_backfill_and_after_disabling(file, settings):
    assert scanning.register(file) is None
    cached = scanning.preload([file])[0]
    assert scanning.state(cached) == scanning.ScanState("not_scanned", "Not scanned", True)
    scanning.require_available(cached, DATA)

    settings.ATTACHMENT_SCANNER_SOCKET = SOCKET
    assert not ScanRequest.objects.exists()
    with pytest.raises(scanning.FileHeld, match="Awaiting scan"):
        scanning.require_available(cached, DATA)

    request = scanning.register(Attachment.objects.get(pk=file.pk))
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    assert scanning.state(cached).available  # This page was loaded before registration.
    with pytest.raises(scanning.FileHeld, match="Awaiting scan"):
        scanning.require_available(cached, DATA)

    scanning.preload([cached])
    assert scanning.state(cached) == scanning.ScanState("pending", "Awaiting scan", False)
    scanning.complete(request)
    scanning.require_available(cached, DATA)
    assert scanning.state(Attachment.objects.get(pk=file.pk)) == scanning.ScanState(
        "clean", "Scanned (clean)", True
    )


@pytest.mark.parametrize(
    ("reason", "message"),
    [
        ("detected", "The scanner detected a threat."),
        ("integrity", "The file did not match its stored details."),
    ],
)
def test_quarantine_survives_disabling_and_displays_fixed_reason(file, settings, reason, message):
    settings.ATTACHMENT_SCANNER_SOCKET = SOCKET
    request = scanning.register(file)
    scanning.complete(request, reason=reason)
    assert scanning.register(file) == request
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    assert scanning.state(file) == scanning.ScanState("quarantined", "Quarantined", False, message)
    with pytest.raises(scanning.FileHeld) as refusal:
        scanning.require_available(file, DATA)
    assert str(refusal.value) == message
    template = Template("{% load file_scans %}{% file_scan file as scan %}{% scan_label scan %}")
    assert template.render(Context({"file": file})) == f"<strong>Quarantined. {message}</strong>"


def test_check_size_digest_and_original_request_even_on_a_clean_result(file, settings):
    with pytest.raises(scanning.IntegrityMismatch):
        scanning.require_available(file, DATA.upper())
    settings.ATTACHMENT_SCANNER_SOCKET = SOCKET
    scanning.complete(scanning.register(file))
    with pytest.raises(scanning.IntegrityMismatch):
        scanning.require_available(file, DATA.upper())
    file.size += 1
    with pytest.raises(scanning.IntegrityMismatch):
        scanning.require_available(file, DATA)
    file.size -= 1
    file.sha256 = inspect_bytes("another.txt", DATA.upper()).sha256
    with pytest.raises(scanning.IntegrityMismatch):
        scanning.require_available(file, DATA.upper())


def test_metadata_queries_distinguish_sources_with_the_same_pk(
    file, settings, django_assert_num_queries
):
    receipt = Receipt.objects.create(fingerprint="a" * 64, outcome="held")
    message = HeldMessage.objects.create(receipt=receipt, verified=False)
    held = HeldFile.objects.create(pk=file.pk, message=message, name="plain.txt", content=DATA)
    settings.ATTACHMENT_SCANNER_SOCKET = SOCKET
    scanning.complete(scanning.register(file))
    scanning.complete(scanning.register(held), reason="detected")
    held = HeldFile.objects.only("pk").get()
    with django_assert_num_queries(1):
        files = scanning.preload(iter([held, file, held]))
        assert files[0] is held
        assert [scanning.state(item).code for item in files] == [
            "quarantined",
            "clean",
            "quarantined",
        ]
    with django_assert_num_queries(1):
        item = scanning.with_scan_state(HeldFile.objects.only("pk")).get()
        assert scanning.state(item).code == "quarantined"
    assert "content" in item.get_deferred_fields()
    assert "content" in held.get_deferred_fields()


def test_history_guards_and_single_definitive_result(file, settings):
    settings.ATTACHMENT_SCANNER_SOCKET = SOCKET
    request = scanning.register(file)
    with pytest.raises(IntegrityError), transaction.atomic():
        ScanResult.objects.create(request=request, reason="unknown")
    scanning.complete(request, reason="detected")
    with pytest.raises(IntegrityError), transaction.atomic():
        scanning.complete(request)
    for statement in (
        "DELETE FROM attachments_scanrequest",
        "UPDATE attachments_scanrequest SET size = 1",
        "DELETE FROM attachments_scanresult",
        "UPDATE attachments_scanresult SET reason = ''",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement)


def test_reverse_migration_preserves_a_pending_hold(file, settings):
    migration = import_module("attachments.migrations.0003_scan_history")
    settings.ATTACHMENT_SCANNER_SOCKET = SOCKET
    with connection.schema_editor() as editor:
        migration.preserve_scans(apps, editor)
        scanning.register(file)
        with pytest.raises(IrreversibleError, match="File scan requests exist"):
            migration.preserve_scans(apps, editor)


@pytest.mark.django_db(transaction=True)
def test_concurrent_registration_queues_one_request(file, settings):
    settings.ATTACHMENT_SCANNER_SOCKET = SOCKET
    ready = Barrier(2)

    def register():
        try:
            item = Attachment.objects.get(pk=file.pk)
            ready.wait(timeout=10)
            return scanning.register(item)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (pool.submit(register) for _ in range(2))
        assert first.result() == second.result() == ScanRequest.objects.get()
