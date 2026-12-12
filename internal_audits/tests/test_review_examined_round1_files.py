"""Round 1. Audit evidence files and the history written by ordinary audit form submissions."""

import hashlib
import json
import re
from pathlib import Path

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.utils.html import strip_tags

from attachments.inspection import inspect_bytes
from attachments.limits import human_size
from core.models import AuditEvent
from internal_audits import services, views
from internal_audits.models import AuditFile, AuditFileBlob, AuditFileDownload
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_pages import form_inputs, main, url
from internal_audits.tests.test_review_audits_round1_forms import browser
from links.models import ExternalRecordLink

pytestmark = pytest.mark.django_db


@pytest.fixture
def stored(running, aud):
    (file,) = go(
        services.add_files,
        aud,
        running,
        description="Bench readings",
        files=[inspect_bytes("bench-readings.txt", b"Result 24.5\n")],
        reason="Keep the supporting evidence.",
    )
    return file


def events_for(response):
    return AuditEvent.objects.filter(request_ref=response["X-Request-ID"])


def test_upload_download_and_withdrawal_can_be_traced_by_request(running, aud, sup, tech, caplog):
    uploader, reader, supervisor = (browser(user) for user in (aud, tech, sup))
    address = url("files-add", running.pk)
    data = b"Synthetic rack 27\n"
    name = "specimen-room-27.txt"
    description = "Archived rack readings"
    caplog.set_level("INFO", logger="lab_ops.request")
    page = uploader.get(address)
    upload = uploader.post(
        address,
        {
            **form_inputs(page),
            "description": description,
            "files": SimpleUploadedFile(name, data),
        },
    )
    assert upload.status_code == 302
    row = AuditFile.objects.get(audit=running)
    event = events_for(upload).get()
    assert event.actor_id == aud.pk
    assert event.after == {
        "file_id": row.pk,
        "size": len(data),
        "content_type": row.content_type,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    download_address = url("file-download", running.pk, row.pk)
    downloaded = reader.get(download_address)
    assert downloaded.content == data
    assert downloaded["Content-Length"] == str(len(data))
    assert row.download_name in downloaded["Content-Disposition"]
    download = AuditFileDownload.objects.get(request_ref=downloaded["X-Request-ID"])
    assert (download.account_id, download.audit_id, download.file_id) == (
        tech.pk,
        running.pk,
        row.pk,
    )
    withdraw_address = url("file-withdraw", running.pk, row.pk)
    withdrawal = supervisor.post(
        withdraw_address,
        {**form_inputs(supervisor.get(withdraw_address)), "reason": "Superseded copy."},
    )
    assert withdrawal.status_code == 302
    withdrawn = events_for(withdrawal).get()
    assert withdrawn.actor_id == sup.pk and withdrawn.reason == "Superseded copy."
    assert withdrawn.before["withdrawn"] is False and withdrawn.after["withdrawn"] is True
    messages = [str(m) for r in (upload, withdrawal) for m in get_messages(r.wsgi_request)]
    outcomes = [
        str(event.before),
        str(event.after),
        str(withdrawn.before),
        str(withdrawn.after),
        *messages,
        caplog.text,
        upload.url,
        withdrawal.url,
        download_address,
        downloaded["Content-Disposition"],
    ]
    assert any("Files added" in msg for msg in messages)
    assert any("File withdrawn" in msg for msg in messages)
    assert all(
        secret not in output for secret in (name, description, data.decode()) for output in outcomes
    )
    ids = {
        getattr(log, "request_id", "") for log in caplog.records if log.name == "lab_ops.request"
    }
    assert {r["X-Request-ID"] for r in (upload, downloaded, withdrawal)} <= ids
    listed = supervisor.get(url("file-downloads", running.pk))
    assert downloaded["X-Request-ID"] in main(listed)
    assert name in main(listed) and "Withdrawn" in main(listed)
    for who in (reader, uploader, supervisor):
        history = who.get(url("detail", running.pk)).context["history"]
        assert [
            (item["title"], item["detail"]) for item in history if item["title"].startswith("File ")
        ] == [("File added", name), ("File withdrawn", name)]


@pytest.mark.parametrize("reuse", [False, True], ids=["new-link", "existing-link"])
def test_record_reference_text_is_absent_from_all_events_of_the_submission(
    client, running, aud, lis, reuse, caplog
):
    identifier, label, note = "AXM-REF-172", "March bench export", "Checked rack twenty."
    if reuse:
        ExternalRecordLink.objects.create(
            system=lis,
            record_type="order",
            identifier=identifier,
            display_label=label,
            created_by=aud,
        )
    client.force_login(aud)
    address = url("examined-record", running.pk)
    caplog.set_level("INFO", logger="lab_ops.request")
    page = client.get(address)
    submitted = client.post(
        address,
        {
            **form_inputs(page),
            "system": lis.pk,
            "record_type": "order",
            "identifier": identifier,
            "display_label": label,
            "note": note,
        },
    )
    assert submitted.status_code == 302
    assert running.examined.get().link.identifier == identifier
    events = events_for(submitted)
    assert events.filter(action="internal_audit.examined_added").count() == 1
    outside_events = [
        submitted.url,
        caplog.text,
        *(str(m) for m in get_messages(submitted.wsgi_request)),
    ]
    assert all(value not in text for value in (identifier, label, note) for text in outside_events)
    recorded = {}
    for event in events:
        payload = json.dumps([event.before, event.after, event.reason])
        found = [
            field
            for field, value in (("identifier", identifier), ("label", label), ("note", note))
            if value in payload
        ]
        if found:
            recorded[event.action] = found
    # Adopted (round 1), adapted: the audit's own events hold none of them. A link the submission
    # creates is recorded in that link's own history with its identifier and label, as for every
    # record in another system that is not person-level (docs/architecture.md, links; decision of
    # the review's resolution, the brief overstated the rule).
    assert recorded == ({} if reuse else {"external_link.created": ["identifier", "label"]})


@pytest.mark.parametrize("length", [4000, 4001])
def test_withdraw_form_counts_a_typed_line_break_once(client, running, sup, stored, length):
    client.force_login(sup)
    address = url("file-withdraw", running.pk, stored.pk)
    page = client.get(address)
    text = "A" * (length - 2) + "\nB"
    response = client.post(address, {**form_inputs(page), "reason": text.replace("\n", "\r\n")})
    if length == 4001:
        assert response.status_code == 200 and "reason" in response.context["form"].errors
        assert fresh(stored).withdrawn_at is None
    else:
        assert response.status_code == 302, (
            response.context["form"].errors.as_text() if response.context else ""
        )
        assert fresh(stored).withdrawal_reason.splitlines() == text.splitlines()


def test_picker_states_the_file_count_and_batch_size_limits(client, running, aud, settings):
    settings.ATTACHMENT_MAX_ENTRY_BYTES = 2 * 1024 * 1024
    settings.ATTACHMENT_MAX_FILES = 3
    client.force_login(aud)
    page = client.get(url("files-add", running.pk))
    field = page.context["form"]["files"]
    markup = main(page)
    native = re.search(r'<input\b[^>]*\btype="file"[^>]*>', markup)
    assert native is not None
    description = re.search(r'aria-describedby="([^"]+)"', native.group())
    hint_id = f"{field.auto_id}-limits"
    assert description is not None and hint_id in description.group(1).split()
    limits = re.search(rf'<span\b[^>]*\bid="{re.escape(hint_id)}"[^>]*>(.*?)</span>', markup, re.S)
    assert limits is not None
    hint = " ".join(strip_tags(limits.group(1)).split())
    assert f"{settings.ATTACHMENT_MAX_FILES} files" in hint
    assert human_size(settings.ATTACHMENT_MAX_ENTRY_BYTES) in hint
    # Adopted (round 1), adapted: the shared picker states the number of files and their total;
    # the page help now says just that, rather than promising the limit for each file there.
    help_text = (
        Path(__file__).resolve().parents[2] / "docs/pages/internal_audits/files-add.json"
    ).read_text()
    assert "states how many files and how much together" in help_text
    assert "states those in force" not in help_text


def test_a_batch_rolls_back_metadata_bytes_events_and_revision(running, aud, monkeypatch):
    revision = fresh(running).revision
    create = AuditFileBlob.objects.create

    def intermittent_write(**fields):
        if fields["file"].original_name == "second.txt":
            raise DatabaseError("simulated storage failure on the second file")
        return create(**fields)

    files = [inspect_bytes(name, b"12\n") for name in ("first.txt", "second.txt")]
    with monkeypatch.context() as patch:
        patch.setattr(AuditFileBlob.objects, "create", intermittent_write)
        with pytest.raises(DatabaseError, match="second file"):
            services.add_files(
                actor=aud,
                audit=running,
                expected_revision=revision,
                files=files,
                description="Results",
                reason="Keep the supporting evidence.",
            )
    assert not AuditFile.objects.filter(audit=running).exists()
    assert not AuditFileBlob.objects.exists()
    events = AuditEvent.objects.filter(
        action="internal_audit.file_added", object_id=str(running.pk)
    )
    assert not events.exists() and fresh(running).revision == revision
    services.add_files(
        actor=aud,
        audit=running,
        expected_revision=revision,
        files=files,
        description="Results",
        reason="Keep the supporting evidence.",
    )
    assert AuditFileBlob.objects.filter(file__audit=running).count() == events.count() == 2
    assert fresh(running).revision == revision + 1


def test_original_withdrawal_wins_across_two_supervisors(running, sup, sup2, stored):
    first, second = browser(sup), browser(sup2)
    address = url("file-withdraw", running.pk, stored.pk)
    one, two = (form_inputs(b.get(address)) for b in (first, second))
    assert first.post(address, {**one, "reason": "Log attached twice."}).status_code == 302
    answer = second.post(address, {**two, "reason": "Superseded edition."})
    assert answer.status_code == 200
    form = answer.context["form"]
    assert (
        services.STALE in form.non_field_errors()
        and form["reason"].value() == "Superseded edition."
    )
    assert fresh(stored).withdrawal_reason == "Log attached twice."
    assert not events_for(answer).exists()


@pytest.mark.django_db(transaction=True)
def test_files_panel_and_history_see_the_same_committed_batch(running, aud, tech):
    from desk.tests.test_review_jobs_account_and_drawn_page import during_page

    reader = browser(tech)
    detail = url("detail", running.pk)

    def add_batch():
        return go(
            services.add_files,
            aud,
            running,
            description="Two readings",
            files=[inspect_bytes("first.txt", b"5.0\n"), inspect_bytes("second.txt", b"4.9\n")],
            reason="Keep the supporting evidence.",
        )

    page = during_page(views, "_history", add_batch, lambda: reader.get(detail))
    for drawn, expected in ((page, []), (reader.get(detail), ["first.txt", "second.txt"])):
        assert [row.original_name for row in drawn.context["files"]] == expected
        assert [
            item["detail"] for item in drawn.context["history"] if item["title"] == "File added"
        ] == expected


def test_description_accepts_200_characters_and_refuses_201(client, running, aud):
    client.force_login(aud)
    address = url("files-add", running.pk)
    original = form_inputs(client.get(address))
    accepted = "A" * 200
    refused = client.post(
        address,
        {
            **original,
            "description": accepted + "B",
            "files": SimpleUploadedFile("log.txt", b"37\n"),
        },
    )
    assert refused.status_code == 200 and "description" in refused.context["form"].errors
    assert not events_for(refused).exists()
    assert not AuditFile.objects.exists()
    response = client.post(
        address,
        {
            **original,
            "description": accepted,
            "files": SimpleUploadedFile("log.txt", b"37\n"),
        },
    )
    assert response.status_code == 302
    assert AuditFile.objects.get(audit=running).description == accepted
    assert events_for(response).get().actor_id == aud.pk
