"""The portable ticket record lists metadata and writes only verified originals."""

from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest
from django.contrib.staticfiles.storage import staticfiles_storage
from django.db import connection, transaction
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext

from accounts.acting import holding
from attachments.inspection import inspect_bytes
from attachments.models import Attachment, AttachmentBlob
from attachments.services import create_request_with_files, withdraw_attachment
from desk.models import ServiceRequest
from desk.record import files as record_files
from desk.record.errors import ExportUnavailable
from desk.services import locked_staff_request, mark_duplicate

from .test_contract import new_request

pytestmark = pytest.mark.django_db


def _ticket(actor, category, *files, **kwargs):
    return create_request_with_files(
        actor=actor,
        category=category,
        subject="Synthetic request",
        first_entry_kind="note",
        first_entry_body="Synthetic note",
        channel="phone",
        files=files,
        **kwargs,
    )


@contextmanager
def _locked(actor, ticket):
    with transaction.atomic(), holding(actor) as current:
        yield locked_staff_request(current, ticket.pk, hold_category=True)


def _render(files, *, archive):
    return render_to_string("desk/record/_files.html", {"files": files, "archive": archive})


@pytest.mark.parametrize("is_supervisor", [False, True])
def test_export_lists_metadata_and_zips_only_permitted_files(
    agent, make_user, category, settings, is_supervisor
):
    supervisor = make_user("record_supervisor", "supervisor")
    actor = supervisor if is_supervisor else agent
    primary = inspect_bytes("original & display.txt", b"original bytes\r\n")
    second = inspect_bytes("original & display.txt", b"another file with the same display name\n")
    withdrawn = inspect_bytes("withdrawn.txt", b"withdrawn bytes\r\n")
    ticket = _ticket(agent, category, primary, second, withdrawn)
    kept, same_name, hidden = ticket.attachments.all()
    withdraw_attachment(actor=supervisor, attachment_id=hidden.pk, reason="Synthetic reason")
    # An upload limit in force now does not invalidate an already inspected original.
    settings.ATTACHMENT_MAX_FILE_BYTES = 1

    with _locked(actor, ticket) as (ticket, actor):
        with CaptureQueriesContext(connection) as queries:
            files = record_files.file_list(actor, ticket)
            report = _render(files, archive=True).encode()
        assert all("attachmentblob" not in query["sql"].lower() for query in queries)
        assert b"original &amp; display.txt" in report
        assert b"withdrawn.txt" in report and b"Withdrawn" in report
        assert b"Synthetic reason" not in report
        assert (b"Only supervisors can include" in report) != is_supervisor

        output = BytesIO()
        included = record_files.write_archive(output, actor, ticket, report, files)

    accepted = [(kept, primary), (same_name, second)]
    if is_supervisor:
        accepted.append((hidden, withdrawn))
    assert included == [attachment for attachment, _ in accepted]
    with staticfiles_storage.open(record_files.STYLESHEET, "rb") as stylesheet:
        expected = {"record.html": report, "record.css": stylesheet.read()}
    for attachment, file in accepted:
        path = f"files/attachment-{attachment.pk}.txt"
        assert path.encode() in report
        expected[path] = file.data
    with ZipFile(output) as archive:
        assert archive.namelist() == [*expected, "SHA256SUMS"]
        assert {path: archive.read(path) for path in expected} == expected
        assert archive.read("SHA256SUMS").decode().splitlines() == [
            f"{sha256(data).hexdigest()}  {path}" for path, data in expected.items()
        ]


def test_files_stay_on_the_ticket_when_a_duplicate_is_linked(agent, category, clinic):
    original = inspect_bytes("continuing.txt", b"This belongs to the continuing ticket.")
    continuing = _ticket(agent, category, original, client=clinic)
    duplicate = new_request(agent, category, client=clinic)
    duplicate = mark_duplicate(
        actor=agent,
        request=duplicate,
        expected_revision=duplicate.revision,
        continuing=continuing,
        continuing_revision=continuing.revision,
        reason="Same issue reported twice",
    )
    with _locked(agent, duplicate) as (ticket, actor):
        files = record_files.file_list(actor, ticket)
        report = _render(files, archive=False).encode()
        assert b"No files are attached" in report
        assert b"continuing.txt" not in report
        assert not record_files.write_archive(BytesIO(), actor, ticket, report, files)


def test_non_readable_ticket_supplies_no_file_rows(agent, make_user, privacy_category):
    supervisor = make_user("record_supervisor", "supervisor")
    file = inspect_bytes("private.txt", b"Synthetic content on a restricted ticket.")
    ticket = _ticket(supervisor, privacy_category, file)
    assert not record_files.file_list(agent, ticket)
    with pytest.raises(ServiceRequest.DoesNotExist):
        record_files.write_archive(BytesIO(), agent, ticket, b"Record", [])


@pytest.mark.parametrize(
    ("extension", "content_type", "data"),
    [
        ("txt", "text/plain", None),
        ("txt", "text/plain", b"wrong length"),
        ("txt", "text/plain", b"wrong"),
        ("txt", "text/html", b"right"),
        ("../txt", "text/plain", b"right"),
    ],
)
def test_zip_refuses_missing_or_unverified_files(agent, category, extension, content_type, data):
    ticket = new_request(agent, category)
    attachment = Attachment.objects.create(
        request=ticket,
        entry=ticket.entries.get(kind="note"),
        original_name="Synthetic private name.txt",
        extension=extension,
        content_type=content_type,
        size=5,
        sha256=sha256(b"right").hexdigest(),
        uploaded_by=agent,
    )
    if data is not None:
        AttachmentBlob.objects.create(attachment=attachment, data=data)

    with _locked(agent, ticket) as (ticket, actor):
        files = record_files.file_list(actor, ticket)
        assert [row.attachment for row in files] == [attachment]
        with pytest.raises(ExportUnavailable, match="An attachment could not be verified") as error:
            record_files.write_archive(BytesIO(), actor, ticket, b"Record", files)
        assert attachment.original_name not in str(error.value)


def test_zip_rechecks_scan_when_writing_an_original(agent, category, settings):
    ticket = _ticket(agent, category, inspect_bytes("sample.txt", b"Example note."))
    with _locked(agent, ticket) as (ticket, actor):
        files = record_files.file_list(actor, ticket)
        assert files[0].permitted
        settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
        with pytest.raises(ExportUnavailable, match="An attachment could not be verified"):
            record_files.write_archive(BytesIO(), actor, ticket, b"Record", files)
