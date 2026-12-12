"""Independent regression checks for files on synthetic quality records."""

import hashlib
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from threading import Barrier, Event
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import KeptDraft, User
from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from attachments.services import add_entry_with_files
from clients.models import PortalAccess
from core.models import AccessRecord, AuditEvent, LabModule
from desk.tests.test_kept_typing import browser_for, end_open, marker
from desk.tests.test_review_jobs_account_and_drawn_page import during_page
from documents.sample import text_pdf
from documents.tests import conftest as document_fixtures
from documents.tests.test_flow import new_document
from documents.tests.test_pages import effective
from jobs.actor import system_account
from nonconformance import capa_services, selectors, services, views
from nonconformance.models import FileDownload, RecordFile, RecordFileBlob, Status
from nonconformance.tests import conftest as nc_fixtures
from nonconformance.tests import test_files as candidate
from nonconformance.tests.test_files import add, fresh, log_file, withdraw
from nonconformance.tests.test_review_kept_typing_nonconformance import (
    PostedControls,
    ready_to_close,
    receipt,
)

pytestmark = pytest.mark.django_db
make_user = nc_fixtures.make_user
agent = nc_fixtures.agent
lead = nc_fixtures.lead
lead2 = nc_fixtures.lead2
tech = nc_fixtures.tech
admin = nc_fixtures.admin
portal = nc_fixtures.portal
clinic = nc_fixtures.clinic
no_role = nc_fixtures.no_role
module_on = nc_fixtures.module_on
quick_password_hasher = nc_fixtures.quick_password_hasher
group = nc_fixtures.group
plain_category = nc_fixtures.plain_category
plain_ticket = nc_fixtures.plain_ticket
quality_team = nc_fixtures.quality_team
director = document_fixtures.director
pdf = document_fixtures.pdf
owned = candidate.owned
other = candidate.other

AUDIENCES = (
    "anonymous",
    "inactive",
    "jobs",
    "no_role",
    "portal",
    "client_services",
    "tech",
    "account_manager",
    "owner",
    "lead",
    "admin",
)
SIGNED_OUT = {"anonymous", "inactive", "jobs"}
READERS = {"client_services", "tech", "account_manager", "owner", "lead", "admin"}
SUPERVISORS = {"lead", "admin"}


def address(action, *ids):
    return reverse(f"nonconformance:{action}", args=ids)


def signed_in_as(request, who, make_user):
    if who == "anonymous":
        return Client()
    if who == "jobs":
        user = system_account()
    elif who == "inactive":
        user = make_user("former", "supervisor", is_active=False)
    elif who in {"account_manager", "client_services"}:
        user = make_user(f"review_{who}", who)
    elif who == "owner":
        user = request.getfixturevalue("agent")
    else:
        user = request.getfixturevalue(who)
    return browser_for(user)


def sample_upload(name="daily-check.txt"):
    return SimpleUploadedFile(name, b"Example reading 4.2 C\n", content_type="text/plain")


@pytest.mark.parametrize("who", AUDIENCES)
@pytest.mark.parametrize("enabled", (True, False), ids=("enabled", "disabled"))
def test_file_addresses_respect_method_role_record_and_module(
    request, who, enabled, make_user, owned, other, agent
):
    [stored] = candidate.add(agent, owned)
    session = signed_in_as(request, who, make_user)
    if not enabled:
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)

    def check(verb, route, ids, allowed, *, missing=False, data=None):
        url = address(route, *ids)
        get_only = route in {"file-download", "file-downloads"}
        if not enabled:
            expected = 404
        elif who in SIGNED_OUT:
            expected = 302
        elif get_only and verb != "get":
            expected = 405
        elif who not in READERS:
            expected = 403
        elif missing:
            expected = 404
        elif who not in allowed:
            expected = 403
        elif verb == "post":
            expected = 302
        else:
            expected = 200
        response = getattr(session, verb)(url, data=data or {})
        assert response.status_code == expected, (verb, url, who, response.status_code)
        if expected == 302:
            dest = reverse("account_login") if who in SIGNED_OUT else address("detail", owned.pk)
            assert urlsplit(response.url).path == dest
        if verb == "head":
            assert response.content == b""
        if route == "file-download" and verb == "get" and expected == 200:
            assert response.content == candidate.LOG
        else:
            assert response.content != candidate.LOG

    for verb in ("head", "post", "get"):
        for route, allowed in (("file-download", READERS), ("file-withdraw", SUPERVISORS)):
            for ids in ((other.pk, stored.pk), (owned.pk, stored.pk + 700)):
                check(verb, route, ids, allowed, missing=True)
        for route, allowed in (("files-add", READERS), ("file-downloads", SUPERVISORS)):
            check(verb, route, (owned.pk + other.pk + 700,), allowed, missing=True)

    for verb in ("head", "get", "post"):
        check(verb, "file-download", (owned.pk, stored.pk), READERS)
        check(verb, "file-downloads", (owned.pk,), SUPERVISORS)
        check(
            verb,
            "files-add",
            (owned.pk,),
            SUPERVISORS | {"owner"},
            data=(
                {
                    "reason": "Preserve the supporting evidence.",
                    "expected_revision": candidate.fresh(owned).revision,
                    "description": "Second reading",
                    "files": sample_upload(),
                }
                if verb == "post"
                else None
            ),
        )
        check(
            verb,
            "file-withdraw",
            (owned.pk, stored.pk),
            SUPERVISORS,
            data=(
                {"expected_revision": candidate.fresh(owned).revision, "reason": "Superseded"}
                if verb == "post"
                else None
            ),
        )

    assert RecordFile.objects.count() == 1 + int(enabled and who in SUPERVISORS | {"owner"})
    assert (candidate.fresh(stored).withdrawn_at is not None) == (enabled and who in SUPERVISORS)
    assert FileDownload.objects.count() == int(enabled and who in READERS)


def post_current(session, action, ids, **values):
    url = address(action, *ids)
    fields = PostedControls(session.get(url)).values
    response = session.post(url, {**fields, **values})
    assert response.status_code == 302, (url, response.context and response.context["form"].errors)
    assert response.url == address("detail", ids[0])


@pytest.mark.parametrize("form_name", ("files-add", "file-withdraw"))
@pytest.mark.parametrize("change", ("closed", "reopened", "new-owner", "added", "withdrawn"))
def test_file_form_drawn_in_a_first_client_respects_changes_from_a_second(
    owned, agent, lead, lead2, tech, form_name, change
):
    first = browser_for(agent if form_name == "files-add" else lead)
    second = browser_for(lead2)
    [stored] = candidate.add(agent, owned)
    if change in {"closed", "reopened"}:
        nc = candidate.fresh(owned)
        nc = services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            status=Status.VERIFICATION,
        )
        nc = services.record_impact(
            reason="Document the results review.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            impact="none",
            impact_assessment="Checked synthetic results.",
        )
        nc = services.record_effectiveness(
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            result="no_action_needed",
            note="Checked.",
        )
        capa_services.record_no_capa(
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            note="No CAPA needed: synthetic example.",
        )
        if change == "reopened" and form_name == "file-withdraw":
            post_current(
                second,
                "close",
                [owned.pk],
                note="Review complete.",
                confirm_username=lead2.username,
                confirm_password=nc_fixtures.PASSWORD,
            )
    url = address(form_name, owned.pk, *([stored.pk] if form_name == "file-withdraw" else []))
    drawn = PostedControls(first.get(url)).values
    if change in {"closed", "reopened"}:
        if not candidate.fresh(owned).is_closed:
            post_current(
                second,
                "close",
                [owned.pk],
                note="Review complete.",
                confirm_username=lead2.username,
                confirm_password=nc_fixtures.PASSWORD,
            )
        if change == "reopened":
            post_current(second, "reopen", [owned.pk], reason="Review another reading.")
    elif change == "new-owner":
        post_current(second, "owner", [owned.pk], owner=tech.pk, reason="Rotating coverage")
    elif change == "added":
        post_current(
            second,
            "files-add",
            [owned.pk],
            description="Other check",
            files=sample_upload(),
            reason="Preserve the supporting evidence.",
        )
    else:
        post_current(second, "file-withdraw", [owned.pk, stored.pk], reason="Wrong day")

    revision = candidate.fresh(owned).revision
    event_count = AuditEvent.objects.filter(action__startswith="nonconformance.").count()
    copies = RecordFile.objects.count()
    note = "Typed before the other person saved."
    posted = (
        {"reason": note}
        if form_name == "file-withdraw"
        else {
            "reason": "Preserve the supporting evidence.",
            "description": note,
            "files": sample_upload("earlier.txt"),
        }
    )
    refused = first.post(url, {**drawn, **posted})
    assert refused.status_code == 200
    assert services.STALE in refused.context["form"].non_field_errors()
    fields = PostedControls(refused).values
    assert fields["expected_revision"] == drawn["expected_revision"]
    assert fields["reason" if form_name == "file-withdraw" else "description"] == note
    assert candidate.fresh(owned).revision == revision
    assert RecordFile.objects.count() == copies
    assert AuditEvent.objects.filter(action__startswith="nonconformance.").count() == event_count


@pytest.mark.parametrize("form_name", ("files-add", "file-withdraw"))
@pytest.mark.parametrize("change", ("deactivated", "last-role-removed"))
def test_ended_staff_access_cannot_save_a_previously_drawn_file_form(
    owned, agent, lead, form_name, change
):
    [stored] = candidate.add(agent, owned)
    user = agent if form_name == "files-add" else lead
    session = browser_for(user)
    url = address(form_name, owned.pk, *([stored.pk] if form_name == "file-withdraw" else []))
    drawn = PostedControls(session.get(url)).values
    if change == "deactivated":
        user.is_active = False
        user.save(update_fields=["is_active"])
    else:
        user.groups.clear()
    posted = (
        {"reason": "Wrong day"}
        if form_name == "file-withdraw"
        else {
            "reason": "Preserve the supporting evidence.",
            "description": "New reading",
            "files": sample_upload(),
        }
    )
    result = session.post(url, {**drawn, **posted})
    if change == "deactivated":
        assert result.status_code == 302 and urlsplit(result.url).path == reverse("account_login")
    else:
        assert result.status_code == 403
    assert RecordFile.objects.count() == 1
    assert candidate.fresh(stored).withdrawn_at is None
    assert candidate.fresh(owned).revision == int(drawn["expected_revision"])


@pytest.mark.parametrize("form_name", ("files-add", "file-withdraw"))
@pytest.mark.parametrize("changed", (False, True), ids=("unchanged", "changed"))
def test_session_limit_restores_file_form_text_and_the_revision_it_was_typed_against(
    owned, agent, lead, lead2, form_name, changed
):
    [stored] = candidate.add(agent, owned)
    adding = form_name == "files-add"
    user = agent if adding else lead
    session = browser_for(user)
    url = address(form_name, owned.pk, *([] if adding else [stored.pk]))
    initial = session.get(url)
    revision = PostedControls(initial).values["expected_revision"]
    token, names, restored = marker(initial)
    field = "description" if adding else "reason"
    assert names == (["description", "reason"] if adding else ["reason"]) and restored is None
    note = "Synthetic overnight reading."
    typed = {field: note}
    if adding:
        typed["reason"] = "Preserve the supporting evidence."
    end_open(user)
    if adding:
        # An ordinary multipart submit after expiration carries both text and a file.
        limited = session.post(
            url,
            {
                **PostedControls(initial).values,
                **typed,
                "files": sample_upload("night-log.txt"),
            },
        )
        assert limited.status_code in (302, 403)
    else:
        assert receipt(session, token, {field: note}) == {"kept": 1, "held": [True]}
    draft = KeptDraft.objects.get(user=user)
    assert draft.values == typed
    if changed:
        second = browser_for(lead2)
        post_current(second, "file-withdraw", [owned.pk, stored.pk], reason="Other shift.")
    session.force_login(user)
    returned = session.get(url)
    controls = PostedControls(returned).values
    assert {key: controls[key] for key in typed} == typed
    assert controls["expected_revision"] == revision
    assert ("This record changed after you typed it" in candidate.main(returned)) == changed
    if adding:
        assert "Files you had chosen were not kept." in candidate.main(returned)
        assert controls["files"] == ""
        absent = session.post(url, {**controls, "files": ""})
        assert absent.status_code == 200 and absent.context["form"].errors["files"]
        assert RecordFile.objects.count() == 1
        controls["files"] = sample_upload("night-log.txt")
    response = session.post(url, controls)
    if changed:
        assert response.status_code == 200
        assert services.STALE in response.context["form"].non_field_errors()
        assert RecordFile.objects.count() == 1
        assert candidate.fresh(stored).withdrawal_reason == "Other shift."
    else:
        assert response.status_code == 302
        if adding:
            assert RecordFile.objects.get(original_name="night-log.txt").description == note
        else:
            assert candidate.fresh(stored).withdrawal_reason == note


@pytest.mark.django_db(transaction=True)
def test_a_record_shows_the_same_withdrawal_state_in_files_and_history(owned, agent, lead, lead2):
    [stored] = candidate.add(agent, owned)
    reader = browser_for(lead)
    writer = browser_for(lead2)
    location = address("detail", owned.pk)
    reason = "Reviewing the other shift."

    def change():
        post_current(writer, "file-withdraw", [owned.pk, stored.pk], reason=reason)

    # The second supervisor finishes withdrawing after Files was read, before History is read.
    result = during_page(views, "_history", change, lambda: reader.get(location))
    assert result.status_code == 200
    listed = next(f for f in result.context["files"] if f.pk == stored.pk)
    history = [e for e in result.context["history"] if e["title"] == "File withdrawn"]
    assert bool(history) == (listed.withdrawn_at is not None), (
        f"Files shows {'withdrawn' if listed.withdrawn_at else 'current'}, "
        f"History shows {len(history)} withdrawal"
    )


def test_the_add_form_warns_who_can_read_a_file_before_upload(client, owned, agent):
    client.force_login(agent)
    response = client.get(address("files-add", owned.pk))
    assert response.status_code == 200
    editing_area = candidate.main(response)
    assert "Do not add a file that names a patient" in editing_area
    assert "every staff" in editing_area.lower(), "The patient warning omits the download audience."


def test_withdrawal_audit_event_values_exclude_the_filename_and_keep_the_reason_as_typed(
    owned, agent, lead
):
    # Adapted (coordinator): the documents now say the event's values never hold the file's name
    # and a withdrawal keeps its reason as typed (docs/product.md), which the reviewer's case
    # showed the earlier wording overstated.
    [stored] = candidate.add(agent, owned)
    reason = f"{stored.original_name} belongs with the next shift."
    candidate.withdraw(lead, stored, reason=reason)
    event = AuditEvent.objects.get(action="nonconformance.file_withdrawn")
    assert stored.original_name not in repr((event.before, event.after))
    assert event.reason == reason


def _intake_post(client, owned, files, description="Instrument check"):
    return client.post(
        reverse("nonconformance:files-add", args=[owned.pk]),
        {
            "reason": "Preserve the supporting evidence.",
            "expected_revision": owned.revision,
            "description": description,
            "files": [
                SimpleUploadedFile(name, data, content_type="application/octet-stream")
                for name, data in files
            ],
        },
    )


def _assert_no_intake_change(owned):
    drawn_revision = owned.revision
    owned.refresh_from_db()
    assert owned.revision == drawn_revision
    assert not RecordFile.objects.filter(nonconformance=owned).exists()
    assert not RecordFileBlob.objects.filter(file__nonconformance=owned).exists()
    assert not AuditEvent.objects.filter(
        action="nonconformance.file_added", object_id=str(owned.pk)
    ).exists()


@pytest.mark.parametrize(
    ("files", "description", "field", "message"),
    [
        ([("a.txt", b"a")] * 3, "Sensor", "files", "at most 2"),
        ([("a.txt", b"12345")], "Sensor", "files", "larger than 4 bytes"),
        ([("a.txt", b"1234"), ("b.csv", b"1,2")], "Sensor", "files", "6 bytes at a time"),
        ([("a.txt", b"ok"), ("b.txt", b"")], "Sensor", "files", "b.txt: the file is empty"),
        ([("a.txt", b"ok"), ("b.bmp", b"123")], "Sensor", "files", "b.bmp: this type"),
        ([("a.txt", b"ok"), ("b.pdf", b"123")], "Sensor", "files", "b.pdf: this is not a PDF"),
        ([("a.txt", b"ok")], "D" * 201, "description", "200"),
        ([("a.txt", b"ok")], "   ", "description", "required"),
        ([], "Sensor", "files", "required"),
    ],
    ids=["count", "per-file", "total", "empty", "type", "mismatch", "length", "blank", "no-files"],
)
def test_form_refuses_the_whole_upload_batch(
    client, owned, agent, files, description, field, message
):
    client.force_login(agent)
    with override_settings(
        ATTACHMENT_MAX_FILES=2, ATTACHMENT_MAX_FILE_BYTES=4, ATTACHMENT_MAX_ENTRY_BYTES=6
    ):
        answer = _intake_post(client, owned, files, description)
    assert answer.status_code == 200
    assert message in " ".join(answer.context["form"].errors[field])
    _assert_no_intake_change(owned)


def test_upload_at_count_size_total_and_description_boundaries(client, owned, agent):
    client.force_login(agent)
    description = "D" * 200
    chosen = [("log.txt", b"1234"), ("table.csv", b"1,")]
    with override_settings(
        ATTACHMENT_MAX_FILES=2, ATTACHMENT_MAX_FILE_BYTES=4, ATTACHMENT_MAX_ENTRY_BYTES=6
    ):
        answer = _intake_post(client, owned, chosen, description)
    assert answer.status_code == 302
    files = RecordFile.objects.filter(nonconformance=owned).select_related("blob").order_by("pk")
    assert files.count() == 2
    for stored, (name, data), mime in zip(files, chosen, ["text/plain", "text/csv"], strict=True):
        assert (stored.original_name, stored.description, stored.content_type) == (
            name,
            description,
            mime,
        )
        assert (stored.size, stored.sha256, bytes(stored.blob.data)) == (
            len(data),
            hashlib.sha256(data).hexdigest(),
            data,
        )


@pytest.mark.parametrize(
    ("setting", "new_limit", "message"),
    [
        ("ATTACHMENT_MAX_FILES", 1, "at most 1"),
        ("ATTACHMENT_MAX_FILE_BYTES", 2, "larger than 2 bytes"),
        ("ATTACHMENT_MAX_ENTRY_BYTES", 4, "4 bytes at a time"),
    ],
)
def test_post_rechecks_limits_after_the_form_inspected_the_files(
    client, owned, agent, monkeypatch, setting, new_limit, message
):
    apply = services.add_files

    def apply_under_new_limit(**kwargs):
        assert [item.data for item in kwargs["files"]] == [b"abc", b"de"]
        with override_settings(**{setting: new_limit}):
            return apply(**kwargs)

    monkeypatch.setattr(services, "add_files", apply_under_new_limit)
    client.force_login(agent)
    answer = _intake_post(client, owned, [("a.txt", b"abc"), ("b.txt", b"de")])
    assert answer.status_code == 200
    form = answer.context["form"]
    assert message in " ".join(form.non_field_errors())
    assert form["description"].value() == "Instrument check"
    assert form["files"].value() == ["a.txt", "b.txt"]
    _assert_no_intake_change(owned)


def test_add_files_help_names_an_individually_oversized_file_in_the_error(client, owned, agent):
    # Adapted (coordinator): the help now says what the form does (files-add.json): a file over
    # the limit for one file is named, unless the files chosen already exceed the total, which is
    # refused for all of them.
    client.force_login(agent)
    with override_settings(ATTACHMENT_MAX_FILE_BYTES=4, ATTACHMENT_MAX_ENTRY_BYTES=4):
        answer = _intake_post(client, owned, [("meter.txt", b"12345")])
    assert answer.status_code == 200
    _assert_no_intake_change(owned)
    errors = answer.context["form"].errors["files"]
    assert any("add up to" in error for error in errors), errors
    with override_settings(ATTACHMENT_MAX_FILE_BYTES=4, ATTACHMENT_MAX_ENTRY_BYTES=100):
        answer = _intake_post(client, owned, [("meter.txt", b"12345")])
    assert answer.status_code == 200
    _assert_no_intake_change(owned)
    errors = answer.context["form"].errors["files"]
    assert any("meter.txt" in error for error in errors), errors


def test_a_pdf_named_as_a_text_file_is_kept_as_text(client, owned, agent):
    # Adapted (coordinator): the help now says a file is checked for the type its extension names,
    # and one that is valid as text is kept as text whatever it holds (files-add.json); the
    # inspection's behaviour predates this change.
    data = text_pdf(["Thermometer check"])
    client.force_login(agent)
    answer = _intake_post(client, owned, [("meter.txt", data)])
    assert answer.status_code == 302
    stored = RecordFile.objects.get(nonconformance=owned)
    assert (stored.original_name, stored.extension, stored.content_type) == (
        "meter.txt",
        "txt",
        "text/plain",
    )


def test_ticket_and_document_downloads_keep_their_audiences_headers_and_bytes(
    plain_ticket,
    agent,
    lead,
    tech,
    director,
    pdf,
    make_user,
    clinic,
    no_role,
    portal,
    admin,
    quality_team,
):
    data = b"Synthetic instrument report.\n"
    entry = add_entry_with_files(
        actor=agent,
        request=plain_ticket,
        expected_revision=plain_ticket.revision,
        kind="reply",
        body="Instrument report",
        files=[inspect_bytes("report.txt", data)],
    )
    attachment = Attachment.objects.get(entry=entry)
    switch = LabModule.objects.create(key="documents", is_enabled=True)
    document = new_document(lead, quality_team)
    version = effective(lead, director, document, pdf, label="2.1")
    ticket_url = reverse("attachments:download", args=[attachment.pk])
    doc_url = reverse("documents:version-file", args=[document.pk, version.pk])
    PortalAccess.objects.create(user=portal, client=clinic, whole_organization=True)
    manager = make_user("manager", "account_manager")
    inactive = make_user("inactive", "technical", is_active=False)
    # A current, unrestricted ticket reply and an effective document.
    audiences = [
        (None, 302, 302),
        (inactive, 302, 302),
        (system_account(), 302, 302),
        (no_role, 403, 403),
        (portal, 200, 403),
        (agent, 200, 200),
        (tech, 200, 200),
        (manager, 200, 200),
        (lead, 200, 200),
        (admin, 200, 200),
    ]
    for account, ticket_status, doc_status in audiences:
        session = Client()
        if account is not None:
            session.force_login(account)
        cases = [
            (
                ticket_url,
                ticket_status,
                data,
                "text/plain",
                f"{plain_ticket.number}-{attachment.pk}.txt",
            ),
            (
                doc_url,
                doc_status,
                pdf.data,
                "application/pdf",
                f"{document.number}-version-2.1.pdf",
            ),
        ]
        for url, expected, content, mime, filename in cases:
            before = AccessRecord.objects.filter(kind="file", ticket_id=plain_ticket.pk).count()
            answer = session.get(url)
            assert answer.status_code == expected, (account, url)
            if expected == 200:
                assert answer.content == bytes(content)
                assert answer["Content-Type"] == mime
                assert answer["Content-Length"] == str(len(content))
                assert answer["Content-Disposition"] == f'attachment; filename="{filename}"'
                assert answer["X-Content-Type-Options"] == "nosniff"
                assert answer["Content-Security-Policy"] == "default-src 'none'; sandbox"
                assert answer["Cross-Origin-Resource-Policy"] == "same-origin"
                assert {"private", "no-store"} <= set(answer["Cache-Control"].split(", "))
            method_status = 302 if expected == 302 else 405
            assert session.head(url).status_code == method_status
            assert session.post(url).status_code == method_status
            recorded = url == ticket_url and expected == 200
            assert AccessRecord.objects.filter(kind="file", ticket_id=plain_ticket.pk).count() == (
                before + int(recorded)
            )
    session = Client()
    session.force_login(lead)
    assert (
        session.get(reverse("attachments:download", args=[attachment.pk + 1000])).status_code == 404
    )
    assert (
        session.get(
            reverse("documents:version-file", args=[document.pk + 1, version.pk])
        ).status_code
        == 404
    )
    assert (
        session.get(
            reverse("documents:version-file", args=[document.pk, version.pk + 1])
        ).status_code
        == 404
    )
    switch.is_enabled = False
    switch.save(update_fields=["is_enabled"])
    for method in (session.get, session.head, session.post):
        assert method(doc_url).status_code == 404


def review_worker(work, *args):
    try:
        return work(*args)
    finally:
        connection.close()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("left", "right"), [("withdraw", "withdraw"), ("withdraw", "add"), ("add", "close")]
)
def test_competing_file_changes_commit_one_revision_and_one_event(
    owned, agent, lead, lead2, left, right
):
    [stored] = candidate.add(agent, owned)
    owned.refresh_from_db()
    if right == "close":
        owned = ready_to_close(owned, agent)
    drawn = owned.revision
    events = AuditEvent.objects.filter(object_type=owned._meta.label_lower, object_id=str(owned.pk))
    previous_events = set(events.values_list("pk", flat=True))
    start = Barrier(2)

    def submit(action, actor):
        data = {"actor": actor, "nc": owned, "expected_revision": drawn}
        start.wait(10)
        try:
            if action == "withdraw":
                services.withdraw_file(
                    **data, record_file=stored, reason=f"Replaced during {actor.username}'s review."
                )
            elif action == "add":
                services.add_files(
                    reason="Support the investigation with evidence.",
                    **data,
                    description="Second check",
                    files=[candidate.log_file("second.txt")],
                )
            else:
                services.close(**data, note="Example check completed.")
        except ValidationError as exc:
            assert exc.messages == [services.STALE]
            return False
        return True

    with ThreadPoolExecutor(2) as pool:
        jobs = [
            pool.submit(review_worker, submit, op, user)
            for op, user in ((left, lead), (right, lead2))
        ]
        results = [job.result(30) for job in jobs]
    assert results.count(True) == 1
    winner = left if results[0] else right
    who = lead if results[0] else lead2
    owned.refresh_from_db()
    stored.refresh_from_db()
    event = events.exclude(pk__in=previous_events).get()
    assert owned.revision == drawn + 1
    assert event.actor_id == who.pk
    assert (
        event.action
        == {
            "add": "nonconformance.file_added",
            "withdraw": "nonconformance.file_withdrawn",
            "close": "nonconformance.closed",
        }[winner]
    )
    assert (owned.status == Status.CLOSED) == (winner == "close")
    assert RecordFile.objects.filter(nonconformance=owned).count() == (2 if winner == "add" else 1)
    assert stored.withdrawn_by_id == (who.pk if winner == "withdraw" else None)
    if winner == "withdraw":
        assert stored.withdrawal_reason == f"Replaced during {who.username}'s review."


@pytest.mark.django_db(transaction=True)
def test_supervisor_download_and_audit_row_agree_across_a_withdrawal(
    owned, agent, lead, lead2, monkeypatch
):
    [stored] = candidate.add(agent, owned)
    owned.refresh_from_db()
    downloading, withdrawing = Client(), Client()
    downloading.force_login(lead)
    withdrawing.force_login(lead2)
    download_url = reverse("nonconformance:file-download", args=[owned.pk, stored.pk])
    withdraw_url = reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk])
    selected, release = Event(), Event()
    read_bytes = selectors.file_bytes

    def finish_reading(record_file):
        assert record_file.withdrawn_at is None
        selected.set()
        assert release.wait(20)
        # The byte query has the same snapshot as the earlier selection in this request.
        assert RecordFile.objects.get(pk=record_file.pk).withdrawn_at is None
        return read_bytes(record_file)

    monkeypatch.setattr(selectors, "file_bytes", finish_reading)
    with ThreadPoolExecutor(1) as pool:
        reading = pool.submit(review_worker, downloading.get, download_url)
        try:
            assert selected.wait(20)
            saved = withdrawing.post(
                withdraw_url, {"expected_revision": owned.revision, "reason": "Replaced."}
            )
            assert saved.status_code == 302
            stored.refresh_from_db()
            assert stored.withdrawn_by_id == lead2.pk
        finally:
            release.set()
        answer = reading.result(30)
    assert answer.status_code == 200
    assert answer.content == candidate.LOG
    row = FileDownload.objects.get()
    assert (row.file_id, row.nonconformance_id) == (stored.pk, owned.pk)
    assert (row.account_id, row.request_ref) == (lead.pk, answer["X-Request-ID"])


@pytest.mark.xfail(
    strict=True,
    reason="Known limit (docs/architecture.md, as on a ticket's Who opened it): a row being "
    "written when the first page was drawn can take a place in later pages",
)
@pytest.mark.django_db(transaction=True)
def test_download_committing_between_pages_does_not_repeat_a_first_page_row(
    owned, agent, lead, lead2, monkeypatch
):
    [stored] = candidate.add(agent, owned)
    FileDownload.objects.bulk_create(
        [FileDownload(account=lead, nonconformance=owned, file=stored) for _ in range(25)]
    )
    ordinary, delayed = Client(), Client()
    ordinary.force_login(lead)
    delayed.force_login(lead2)
    url = reverse("nonconformance:file-download", args=[owned.pk, stored.pk])
    history_url = reverse("nonconformance:file-downloads", args=[owned.pk])
    inserted, release = Event(), Event()
    insert = FileDownload.objects.bulk_create

    def hold_one_commit(rows, **kwargs):
        if rows[0].account_id != lead2.pk:
            return insert(rows, **kwargs)
        with transaction.atomic():
            result = insert(rows, **kwargs)
            inserted.set()
            assert release.wait(20)
        return result

    monkeypatch.setattr(FileDownload.objects, "bulk_create", hold_one_commit)
    with ThreadPoolExecutor(1) as pool:
        in_flight = pool.submit(review_worker, delayed.get, url)
        try:
            assert inserted.wait(20)
            assert ordinary.get(url).status_code == 200
            first = ordinary.get(history_url)
            assert first.status_code == 200
            first_page = first.context["page_obj"]
            seen = {row.pk for row in first_page}
            assert len(seen) == 25 and first_page.paginator.count == 26
            next_link = re.search(r'href="([^"]+)" rel="next"', first.text)
            assert next_link
        finally:
            release.set()
        assert in_flight.result(30).status_code == 200
    second = ordinary.get(history_url + unescape(next_link[1]))
    assert second.status_code == 200
    second_page = second.context["page_obj"]
    remaining = {row.pk for row in second_page}
    assert seen.isdisjoint(remaining), f"Already shown on page one: {sorted(seen & remaining)}"
    assert len(remaining) == 1 and second_page.paginator.count == first_page.paginator.count


@pytest.mark.django_db
def test_closing_help_allows_file_withdrawal_while_record_stays_closed(owned, agent, lead):
    from core.page_docs import document_for_route

    [stored] = candidate.add(agent, owned)
    closed = candidate.close_record(owned, agent, lead)
    before = closed.revision
    candidate.withdraw(lead, stored)
    closed.refresh_from_db()
    assert closed.status == Status.CLOSED and closed.revision == before + 1
    help_text = " ".join(document_for_route("nonconformance:close")["good_to_know"]).lower()
    if "a closed record does not change" in help_text:
        assert "withdraw" in help_text and "file" in help_text, help_text


def test_review_file_events_history_and_request_metadata(client, owned, agent, lead, caplog):
    names = ["review-night-reading.txt", "review-morning-reading.txt"]
    contents = [b"synthetic night reading", b"synthetic dawn reading"]
    description = "Review refrigerator readings"
    reason = "Superseded by a logger export"
    caplog.set_level(logging.INFO)
    client.force_login(agent)
    response = client.post(
        reverse("nonconformance:files-add", args=[owned.pk]),
        {
            "reason": "Preserve the supporting evidence.",
            "expected_revision": owned.revision,
            "description": description,
            "files": [
                SimpleUploadedFile(name, data) for name, data in zip(names, contents, strict=True)
            ],
        },
    )
    assert response.status_code == 302
    files = list(owned.files.order_by("id"))
    assert [one.original_name for one in files] == names
    evidence = [response.url, *map(str, get_messages(response.wsgi_request))]
    client.force_login(lead)
    withdrawal = client.post(
        reverse("nonconformance:file-withdraw", args=[owned.pk, files[0].pk]),
        {"expected_revision": fresh(owned).revision, "reason": reason},
    )
    assert withdrawal.status_code == 302
    evidence += [withdrawal.url, *map(str, get_messages(withdrawal.wsgi_request))]
    events = list(
        AuditEvent.objects.filter(
            action__in=(
                "nonconformance.file_added",
                "nonconformance.file_withdrawn",
            )
        ).order_by("occurred_at")
    )
    assert len(events) == 3
    for event, stored, data, answered, actor in zip(
        events,
        [*files, files[0]],
        [*contents, contents[0]],
        [response, response, withdrawal],
        [agent, agent, lead],
        strict=True,
    ):
        expected = {
            "file_id": stored.pk,
            "content_type": "text/plain",
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        assert event.object_type == "nonconformance.nonconformance"
        assert event.object_id == str(owned.pk)
        assert event.actor_id == actor.pk and event.request_ref == answered["X-Request-ID"]
        if event.action.endswith("withdrawn"):
            assert event.before == dict(expected, withdrawn=False)
            assert event.after == dict(expected, withdrawn=True)
            assert event.reason == reason
        else:
            assert event.before == {} and event.after == expected
            assert event.reason == "Preserve the supporting evidence."
    detail = client.get(reverse("nonconformance:detail", args=[owned.pk]))
    assert detail.status_code == 200
    history = [row for row in detail.context["history"] if row["title"].startswith("File ")]
    assert [(row["title"], row["detail"], row["reason"]) for row in history] == [
        ("File added", names[0], "Preserve the supporting evidence."),
        ("File added", names[1], "Preserve the supporting evidence."),
        ("File withdrawn", names[0], reason),
    ]
    evidence += [repr(list(AuditEvent.objects.values())), caplog.text]
    assert "method=POST" in caplog.text
    for private_value in [*names, description, *(data.decode() for data in contents)]:
        assert private_value not in "\n".join(evidence)


@pytest.mark.parametrize("operation", ["add", "withdraw"])
def test_review_failed_audit_rolls_back_entire_file_change(
    owned, agent, lead, monkeypatch, operation
):
    stored = add(agent, owned)[0] if operation == "withdraw" else None
    before = fresh(owned).revision
    target_action = (
        "nonconformance.file_added" if stored is None else "nonconformance.file_withdrawn"
    )
    original = services.record_event
    calls = 0

    def record_then_refuse(**kwargs):
        nonlocal calls
        if kwargs["action"] == target_action:
            calls += 1
        if calls == (2 if stored is None else 1):
            raise DatabaseError("Synthetic audit writer is unavailable")
        return original(**kwargs)

    monkeypatch.setattr(services, "record_event", record_then_refuse)
    with pytest.raises(DatabaseError, match="Synthetic audit writer"):
        if stored is None:
            add(agent, owned, files=[log_file("first.txt"), log_file("second.txt")])
        else:
            withdraw(lead, stored)
    assert fresh(owned).revision == before
    assert not AuditEvent.objects.filter(action=target_action).exists()
    if stored is None:
        assert not RecordFile.objects.exists() and not RecordFileBlob.objects.exists()
    else:
        assert fresh(stored).withdrawn_at is None and fresh(stored).withdrawal_reason == ""


def test_review_postgres_guards_remain_after_refused_migration(owned, agent, client):
    stored = add(agent, owned)[0]
    client.force_login(agent)
    url = reverse("nonconformance:file-download", args=[owned.pk, stored.pk])
    assert client.get(url).status_code == 200
    row = FileDownload.objects.get(file=stored)
    blob = RecordFileBlob.objects.filter(file=stored)
    download = FileDownload.objects.filter(pk=row.pk)
    file_rows = RecordFile.objects.filter(pk=stored.pk)
    with pytest.raises(DatabaseError, match="Nonconformance files exist"), transaction.atomic():
        # Reversing 0005 first alters tables this test's rows still hold deferred triggers on.
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("nonconformance", "0001_initial")])
    assert (
        MigrationRecorder(connection)
        .migration_qs.filter(app="nonconformance", name="0002_files")
        .exists()
    )
    for manager, change in (
        (file_rows, {"scan_status": stored.scan_status}),
        (blob, {"data": b"Sample replacement"}),
        (download, {"request_ref": "different-synthetic-request"}),
    ):
        with (
            pytest.raises(DatabaseError, match="cannot be changed|cannot be updated"),
            transaction.atomic(),
        ):
            manager.update(**change)
    for table, field, pk in (
        ("nonconformance_recordfile", "id", stored.pk),
        ("nonconformance_recordfileblob", "file_id", stored.pk),
        ("nonconformance_filedownload", "id", row.pk),
    ):
        with (
            pytest.raises(DatabaseError, match="cannot be"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"DELETE FROM {table} WHERE {field} = %s", [pk])
    assert hashlib.sha256(bytes(blob.get().data)).hexdigest() == stored.sha256
    assert download.get().account_id == agent.pk


def test_review_seed_twice_and_reset_restore_the_refrigerator_file(client, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", uuid4().hex)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("seed_demo", verbosity=0)

    def refrigerator_log():
        stored = RecordFile.objects.get()
        assert stored.nonconformance.title == "Specimen storage refrigerator above range overnight"
        assert stored.added_by.username == "demo_technical"
        assert stored.content_type == "application/pdf" and stored.withdrawn_at is None
        data = bytes(RecordFileBlob.objects.get(file=stored).data)
        assert b"temperature log" in data and b"synthetic example" in data
        assert stored.size == len(data) and stored.sha256 == hashlib.sha256(data).hexdigest()
        event = AuditEvent.objects.get(action="nonconformance.file_added")
        assert event.actor_id == stored.added_by_id and event.object_id == str(
            stored.nonconformance_id
        )
        assert event.after["file_id"] == stored.pk and event.after["sha256"] == stored.sha256
        return stored, event, data

    seeded, original_event, original_data = refrigerator_log()
    call_command("seed_demo", verbosity=0)
    repeated, same_event, same_data = refrigerator_log()
    assert (repeated.pk, same_event.pk, same_data) == (seeded.pk, original_event.pk, original_data)
    admin = User.objects.get(username="demo_admin")
    extra = add(admin, repeated.nonconformance)[0]
    withdraw(admin, repeated, reason="Demonstration visitor correction")
    client.force_login(admin)
    assert (
        client.get(
            reverse("nonconformance:file-download", args=[extra.nonconformance_id, extra.pk])
        ).status_code
        == 200
    )
    assert FileDownload.objects.filter(file=extra).count() == 1
    call_command("reset_demo", interactive=False, verbosity=0)
    restored, _, restored_data = refrigerator_log()
    assert restored.original_name == seeded.original_name and restored_data == original_data
    assert not FileDownload.objects.exists()
    assert RecordFileBlob.objects.count() == 1
    assert not AuditEvent.objects.filter(action="nonconformance.file_withdrawn").exists()


@pytest.mark.xfail(
    strict=True,
    reason="Known limit (docs/architecture.md): a demonstration reset between the read and "
    "the deferred row restarts the ids",
)
@pytest.mark.django_db(transaction=True)
def test_review_reset_does_not_attribute_an_old_download_to_a_reseeded_file(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.db import connections

    from core import access

    monkeypatch.setenv("DEMO_PASSWORD", uuid4().hex)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("reset_demo", interactive=False, verbosity=0)
    refrigerator = RecordFile.objects.get().nonconformance
    admin = User.objects.get(username="demo_admin")
    old_bytes = b"Synthetic refrigerator logger output from before reset"
    original = add(admin, refrigerator, files=[log_file("earlier-log.txt", old_bytes)])[0]
    client.raise_request_exception = False
    client.force_login(admin)
    response_ready, reset_finished = Event(), Event()
    write_records = access.write

    def wait_before_writing(request, records):
        if any(isinstance(row, FileDownload) for row in records):
            response_ready.set()
            assert reset_finished.wait(60)
        return write_records(request, records)

    monkeypatch.setattr(access, "write", wait_before_writing)

    def download():
        try:
            return client.get(
                reverse("nonconformance:file-download", args=[refrigerator.pk, original.pk])
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(download)
        try:
            assert response_ready.wait(30)
            call_command("reset_demo", interactive=False, verbosity=0)
            after_reset = RecordFile.objects.get().nonconformance
            new_bytes = b"Synthetic refrigerator calibration from after reset"
            add(
                User.objects.get(username="demo_admin"),
                after_reset,
                files=[log_file("later-calibration.txt", new_bytes)],
            )
        finally:
            reset_finished.set()
        response = pending.result(timeout=30)
    if response.status_code == 200:
        recorded_file = FileDownload.objects.get(request_ref=response["X-Request-ID"]).file
        assert response.content == old_bytes
        assert recorded_file.sha256 == hashlib.sha256(response.content).hexdigest(), (
            f"Downloaded {original.original_name}, recorded {recorded_file.original_name}"
        )
    else:
        assert response.content != old_bytes
        assert not FileDownload.objects.filter(request_ref=response["X-Request-ID"]).exists()


@pytest.mark.parametrize("who", AUDIENCES)
def test_withdrawn_file_name_and_content_follow_the_viewers_role(
    request, who, make_user, owned, agent, lead
):
    [stored] = candidate.add(agent, owned)
    candidate.withdraw(lead, stored)
    session = signed_in_as(request, who, make_user)
    url = address("file-download", owned.pk, stored.pk)
    if who in READERS:
        detail = session.get(address("detail", owned.pk))
        panel = (
            candidate.main(detail)
            .split('aria-labelledby="files-heading"', 1)[1]
            .split("</table>", 1)[0]
        )
        assert stored.original_name in panel and "Withdrawn" in panel
        assert (f'href="{url}"' in panel) == (who in SUPERVISORS)
    answer = session.get(url)
    if who in SUPERVISORS:
        assert (answer.status_code, answer.content) == (200, candidate.LOG)
        download = FileDownload.objects.get()
        assert download.request_ref == answer["X-Request-ID"]
    else:
        assert answer.status_code == (302 if who in SIGNED_OUT else 403)
        assert answer.content != candidate.LOG
        assert not FileDownload.objects.exists()


def test_download_history_is_scoped_to_one_record_and_separate_from_the_audit_workspace(
    owned, other, agent, lead
):
    from django.contrib.auth.models import Permission

    [first] = candidate.add(lead, owned)
    [second] = candidate.add(lead, other)
    reviewer = browser_for(lead)
    lead.user_permissions.add(Permission.objects.get(codename="review_audit_records"))
    total = AccessRecord.objects.count()
    for nc in (owned, other):
        assert reviewer.get(address("detail", nc.pk)).status_code == 200
    assert AccessRecord.objects.count() == total and not FileDownload.objects.exists()
    reader = browser_for(agent)
    refs = []
    for stored in (first, second):
        sent = reader.get(address("file-download", stored.nonconformance_id, stored.pk))
        assert sent.status_code == 200
        refs.append(sent["X-Request-ID"])
    for nc, expected, elsewhere in ((owned, refs[0], refs[1]), (other, refs[1], refs[0])):
        listing = reviewer.get(address("file-downloads", nc.pk))
        assert listing.status_code == 200
        assert expected in candidate.main(listing) and elsewhere not in candidate.main(listing)
        assert listing.context["page_obj"].paginator.count == 1
    workspace = reviewer.get(reverse("audit_review:access"))
    assert workspace.status_code == 200 and workspace.context["total"] == total
    assert all(ref not in candidate.main(workspace) for ref in refs)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "atomic_requests",
    (
        False,
        pytest.param(
            True,
            marks=pytest.mark.xfail(
                strict=True, reason="Known limit: ATOMIC_REQUESTS readings are READ COMMITTED"
            ),
        ),
    ),
    ids=("default", "atomic-requests"),
)
def test_first_downloads_page_consistently_shows_which_files_were_withdrawn(
    owned, agent, lead, lead2, monkeypatch, atomic_requests
):
    monkeypatch.setitem(connection.settings_dict, "ATOMIC_REQUESTS", atomic_requests)
    [stored] = candidate.add(agent, owned)
    url = address("file-download", owned.pk, stored.pk)
    first, second = browser_for(lead), browser_for(lead2)
    assert first.get(url).status_code == 200

    def download_then_withdraw():
        assert second.get(url).status_code == 200
        post_current(second, "file-withdraw", [owned.pk, stored.pk], reason="Later shift's log.")

    # Before the second download there was one row showing a current file. By the
    # time it was withdrawn, the two completed downloads were both in the ledger.
    listing = during_page(
        selectors,
        "newest_download",
        download_then_withdraw,
        lambda: first.get(address("file-downloads", owned.pk)),
        before=False,
    )
    assert listing.status_code == 200
    rows = list(listing.context["page_obj"])
    assert (len(rows), rows[0].file.is_withdrawn) in ((1, False), (2, False), (2, True))
