"""Ticket attachments retain their ordinary visibility while the original is held."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from django.urls import reverse
from django.utils import timezone

from attachments import scan_job, scanning
from attachments.inspection import inspect_bytes
from attachments.models import ScanRequest
from attachments.services import add_entry_with_files
from core.models import AccessKind, AccessRecord, AuditEvent


@pytest.fixture
def files(settings, agent, staff_request):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    ticket = staff_request()
    entry = add_entry_with_files(
        actor=agent,
        request=ticket,
        kind="reply",
        body="Synthetic reply.",
        expected_revision=ticket.revision,
        files=[
            inspect_bytes("directions.txt", b"West entrance"),
            inspect_bytes("hours.txt", b"Tuesday morning"),
            inspect_bytes("contact.txt", b"Reception desk"),
        ],
    )
    ticket.refresh_from_db()
    return ticket, *entry.attachments.all()


def complete(file, reason=""):
    request = ScanRequest.objects.get(source=file._meta.label_lower, object_id=file.pk)
    scanning.complete(request, reason=reason)


def download(file):
    return reverse("attachments:download", args=[file.pk])


def test_ticket_download_requires_both_access_and_an_available_scan(
    client, files, supervisor, clinic_portal, north_portal
):
    ticket, clean, held, pending = files
    staff = reverse("desk:request-detail", args=[ticket.pk])
    portal = reverse("portal:request-detail", args=[ticket.number])
    client.force_login(north_portal)
    assert client.get(download(held)).status_code == 404
    client.force_login(clinic_portal)
    assert client.get(download(clean)).status_code == 403
    assert not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()
    complete(clean)
    complete(held, "detected")
    for actor, url in ((supervisor, staff), (clinic_portal, portal)):
        client.force_login(actor)
        page = client.get(url).content.decode()
        assert "Files stay unavailable until they pass a scan." in page
        assert "Files are not scanned for viruses.</span>" not in page
        assert "Awaiting scan" in page and "Scanned (clean)" in page
        assert "Quarantined. The scanner detected a threat." in page
        assert f'href="{download(clean)}"' in page
        assert client.get(download(clean)).content == b"West entrance"
        for file in (held, pending):
            assert file.original_name in page and f'href="{download(file)}"' not in page
            assert client.get(download(file)).status_code == 403
    assert (
        list(AccessRecord.objects.filter(kind=AccessKind.FILE).values_list("object_id", flat=True))
        == [str(clean.pk)] * 2
    )


def test_supervisor_can_withdraw_a_quarantined_file_without_releasing_it(
    client, files, supervisor, clinic_portal, settings, monkeypatch
):
    ticket, _, held, pending = files
    monkeypatch.setattr(scan_job, "BATCH_SIZE", 2)
    monkeypatch.setattr("attachments.clamd.scan", lambda data: data != b"Tuesday morning")
    scan_job.run(timezone.now())
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    client.force_login(supervisor)
    assert client.get(download(pending)).status_code == 403
    withdraw = reverse("attachments:withdraw", args=[held.pk])
    assert b"Quarantined" in client.get(withdraw).content
    assert client.post(withdraw, {"reason": "Wrong file."}).status_code == 302
    staff = client.get(reverse("desk:request-detail", args=[ticket.pk])).content.decode()
    assert "Withdrawn" in staff and "Quarantined" in staff
    assert f'href="{download(held)}"' not in staff
    assert client.get(download(held)).status_code == 403
    client.force_login(clinic_portal)
    portal = client.get(reverse("portal:request-detail", args=[ticket.number])).content.decode()
    # Help describes every state, including ones no longer shown on this ticket.
    conversation = portal[portal.index("<main") : portal.index("</main>")]
    assert held.original_name not in portal
    assert "Quarantined" not in conversation
    assert f'href="{download(held)}"' not in portal
    assert client.get(download(held)).status_code == 404


def test_exports_keep_scan_details_and_only_include_available_originals(client, files, supervisor):
    ticket, clean, held, pending = files
    complete(clean)
    complete(held, "detected")
    client.force_login(supervisor)
    url = reverse("desk:request-export", args=[ticket.pk])
    for kind in ("html", "zip"):
        response = client.post(url, {"format": kind, "expected_revision": ticket.revision})
        report = b"".join(response.streaming_content)
        if kind == "zip":
            with ZipFile(BytesIO(report)) as archive:
                report = archive.read("record.html")
                path = f"files/attachment-{clean.pk}.txt"
                assert [p for p in archive.namelist() if p.startswith("files/")] == [path]
                assert archive.read(path) == b"West entrance"
                assert archive.read("SHA256SUMS").count(b"files/") == 1
        assert b"Awaiting scan" in report and b"Scanned (clean)" in report
        assert b"Quarantined. The scanner detected a threat." in report
        assert report.count(b"This file is excluded from the ZIP.") == 2
        for file in (held, pending):
            assert file.original_name.encode() in report
            assert f"files/attachment-{file.pk}.txt".encode() not in report
        event = AuditEvent.objects.get(action="request.record_exported", after__format=kind)
        assert event.after["listed_file_count"] == 3
        assert event.after["file_count"] == (1 if kind == "zip" else 0)
    assert AccessRecord.objects.get(kind=AccessKind.FILE).object_id == str(clean.pk)
