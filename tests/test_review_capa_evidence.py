"""Independent CAPA action evidence regression checks using synthetic laboratory records."""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from html import unescape
from io import StringIO
from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError, connection, connections, transaction
from django.test import Client
from django.urls import reverse

from accounts.models import KeptDraft
from core import signoffs
from core.models import AuditEvent, LabModule, SignOff
from desk.tests.test_kept_typing import browser_for, end_open
from links import services as link_services
from links.tests.conftest import lis as lis
from nonconformance import capa_selectors, capa_services, services, signing
from nonconformance.models import (
    Capa,
    CapaActionState,
    CapaEvidenceDownload,
    CapaEvidenceFile,
    CapaEvidenceLink,
    CapaStatus,
)
from nonconformance.tests import conftest as people
from nonconformance.tests import test_capa_evidence as evidence
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests import test_kept_typing as typing
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls
from nonconformance.tests.test_signed_closing import NcKind, hidden
from tests.test_demo_seed import SHARED
from tests.test_request_logging import capture

pytestmark = pytest.mark.django_db

admin = people.admin
agent = people.agent
clinic = people.clinic
group = people.group
plain_category = people.plain_category
plain_ticket = people.plain_ticket
lead = people.lead
lead2 = people.lead2
make_user = people.make_user
module_on = people.module_on
no_role = people.no_role
plain_static_storage = people.plain_static_storage
portal = people.portal
quick_password_hasher = people.quick_password_hasher
tech = people.tech
ctx = plan.ctx
helper = plan.helper
manager = evidence.manager
world = evidence.world


def test_download_with_accented_punctuation_in_original_name(client, world):
    original = 'Février "équipe", relevé.csv'
    contents = b"shift,observations\nday,12\n"
    client.force_login(world.tech)
    response = client.post(
        evidence.route_url(world, "add"),
        {
            "reason": "Preserve the supporting evidence.",
            "expected_revision": plan.rev(world),
            "description": "Shift observations for review",
            "files": SimpleUploadedFile(original, contents, content_type="text/plain"),
        },
    )
    assert response.status_code == 302
    stored = CapaEvidenceFile.objects.get(action=world.action)
    assert stored.original_name == "Février équipe, relevé.csv"
    downloaded = client.get(evidence.route_url(world, "download", stored=stored))
    assert downloaded.status_code == 200 and downloaded.content == contents
    assert downloaded["Content-Type"] == "text/csv"
    assert downloaded["Content-Length"] == str(len(contents))
    assert downloaded["Content-Disposition"] == (
        f'attachment; filename="{world.capa.number}-evidence-{stored.pk}.csv"'
    )
    assert downloaded["X-Content-Type-Options"] == "nosniff"
    assert "no-store" in downloaded["Cache-Control"]
    assert downloaded["Cross-Origin-Resource-Policy"] == "same-origin"
    assert downloaded["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert CapaEvidenceDownload.objects.get(file=stored).request_ref == downloaded["X-Request-ID"]


@pytest.mark.parametrize(
    "limit,value,code",
    [
        ("ATTACHMENT_MAX_FILES", 1, "count"),
        ("ATTACHMENT_MAX_FILE_BYTES", 7, "size"),
        ("ATTACHMENT_MAX_ENTRY_BYTES", 12, "total"),
    ],
)
def test_evidence_service_rechecks_deployment_limits_after_inspection(
    world, settings, limit, value, code
):
    files = [evidence.log_file(name, b"reading\n") for name in ("first.txt", "second.txt")]
    before = (evidence.counts(), plan.rev(world))
    setattr(settings, limit, value)
    with pytest.raises(ValidationError) as refused:
        evidence.add_files(world, files=files)
    assert refused.value.code == code
    assert (evidence.counts(), plan.rev(world)) == before


def test_refused_upload_and_missing_file_bytes_in_request_log(client, world):
    client.force_login(world.tech)
    name, description = "review-sheet.pdf", "Shift notes for the courier review"
    contents = b"Synthetic review readings"
    before = (evidence.counts(), plan.rev(world))
    output, handler = capture()
    try:
        refused = client.post(
            evidence.route_url(world, "add"),
            {
                "reason": "Preserve the supporting evidence.",
                "expected_revision": plan.rev(world),
                "description": description,
                "files": SimpleUploadedFile(name, contents, content_type="application/pdf"),
            },
        )
        assert refused.status_code == 200
        assert name in str(refused.context["form"].errors["files"])
        assert (evidence.counts(), plan.rev(world)) == before
        inspected = evidence.log_file("review-courier.txt", contents)
        stored = CapaEvidenceFile.objects.create(
            action=world.action,
            description=description,
            original_name=inspected.name,
            content_type=inspected.content_type,
            extension=inspected.extension,
            size=inspected.size,
            sha256=inspected.sha256,
            added_by=world.tech,
        )
        missing = client.get(evidence.route_url(world, "download", stored=stored))
        assert missing.status_code == 404
        assert not CapaEvidenceDownload.objects.exists()
    finally:
        logging.getLogger().removeHandler(handler)
    lines = output.getvalue()
    for response in (refused, missing):
        assert response["X-Request-ID"] in lines
    for value in (name, description, contents.decode(), inspected.name):
        assert value not in lines


def test_download_record_write_failure_at_the_database_boundary(client, world, monkeypatch):
    (stored,) = evidence.add_files(world)
    client.force_login(world.tech)
    client.raise_request_exception = False
    attempted = []

    def fail_write(rows):
        attempted.extend(rows)
        raise DatabaseError(stored.original_name)

    monkeypatch.setattr(CapaEvidenceDownload.objects, "bulk_create", fail_write)
    output, handler = capture()
    try:
        response = client.get(evidence.route_url(world, "download", stored=stored))
    finally:
        logging.getLogger().removeHandler(handler)
    assert response.status_code == 500 and evidence.LOG not in response.content
    assert [row.file_id for row in attempted] == [stored.pk]
    assert not CapaEvidenceDownload.objects.exists()
    assert "DatabaseError" in output.getvalue()
    assert stored.original_name not in output.getvalue()


@pytest.mark.parametrize(
    "audience",
    ["anonymous", "inactive", "no_role", "portal", "manager", "agent", "tech", "lead", "admin"],
)
@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
def test_head_of_evidence_and_related_pages(client, world, make_user, audience, enabled):
    (stored,) = evidence.add_files(world)
    record = evidence.link_record(world)
    subject = [world.capa.pk, world.action.pk]
    detail_url = reverse("nonconformance:capa-detail", args=subject[:1])
    link_url = reverse("link_records:link-detail", args=[record.link_id])
    done_url = reverse("nonconformance:capa-action-done", args=subject)
    verify_url = reverse("nonconformance:capa-action-verify", args=subject)
    if audience == "inactive":
        client.force_login(make_user("former-reader", "supervisor", is_active=False))
    elif audience != "anonymous":
        client.force_login(getattr(world, audience))

    signed_out = audience in ("anonymous", "inactive")
    staff = audience in evidence.STAFF
    can_add = audience in evidence.ADDERS
    supervisor = audience in evidence.SUPERVISORS
    can_verify = supervisor or audience == "agent"
    if not enabled:
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)

    def expected_status(permitted, *, module_required=True, get_only=False):
        if module_required and not enabled:
            return 404
        if signed_out:
            return 302
        if get_only:
            return 405
        return 200 if permitted else 403

    for name, permitted, get_only in (
        ("add", can_add, False),
        ("link", can_add, False),
        ("unlink", can_add, False),
        ("withdraw", supervisor, False),
        ("download", staff, True),
        ("downloads", supervisor, True),
    ):
        url = evidence.route_url(world, name, row=record, stored=stored)
        expected = expected_status(permitted, get_only=get_only)
        response = client.head(url)
        assert response.status_code == expected, (name, audience)
        assert response.content == b""
        if audience == "inactive":
            for method in (client.get, client.post):
                assert method(url).status_code == expected
    for url, permitted in ((detail_url, staff), (done_url, can_add), (link_url, staff)):
        expected = expected_status(permitted, module_required=url != link_url)
        for method in (client.get, client.head):
            response = method(url)
            assert response.status_code == expected, (url, audience)
    if enabled:
        evidence.finished(world)
    expected = expected_status(can_verify)
    for method in (client.get, client.head):
        assert method(verify_url).status_code == expected
    assert not CapaEvidenceDownload.objects.exists()


@pytest.mark.xfail(
    strict=True,
    reason="Documented limit, as on a nonconformance's Who downloaded its files page and a "
    "ticket's Who opened it: a download whose row was being written when the first page was "
    "drawn can still join the later pages and move a row to the next one (docs/architecture.md).",
)
@pytest.mark.django_db(transaction=True)
def test_download_history_pages_keep_their_membership_when_a_download_commits_late(client, world):
    (stored,) = evidence.add_files(world)
    download_url = evidence.route_url(world, "download", stored=stored)
    history_url = evidence.route_url(world, "downloads")
    reader = Client()
    reader.force_login(world.tech)
    client.force_login(world.lead)
    for _ in range(25):
        assert reader.get(download_url).status_code == 200

    inserted, allow_commit = Event(), Event()

    def pause_one_download():
        other = Client()
        try:
            other.force_login(world.agent)

            def wait_at_insert(execute, sql, params, many, execution):
                result = execute(sql, params, many, execution)
                if sql.startswith("INSERT INTO") and CapaEvidenceDownload._meta.db_table in sql:
                    inserted.set()
                    assert allow_commit.wait(10)
                return result

            with connection.execute_wrapper(wait_at_insert):
                response = other.get(download_url)
            assert response.status_code == 200
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(pause_one_download)
        try:
            assert inserted.wait(10)
            assert reader.get(download_url).status_code == 200
            first = client.get(history_url)
            first_rows = [row.pk for row in first.context["page_obj"]]
            assert first.context["page_obj"].paginator.count == 26
            match = re.search(r'<a[^>]+href="([^"]+)"[^>]+rel="next"', first.content.decode())
            assert match
            next_url = history_url + unescape(match[1])
        finally:
            allow_commit.set()
        pending.result(timeout=10)

    second = client.get(next_url)
    second_rows = [row.pk for row in second.context["page_obj"]]
    assert set(first_rows).isdisjoint(second_rows), "A download appears on both pages."
    assert second.context["page_obj"].paginator.count == 26
    assert client.get(history_url).context["page_obj"].paginator.count == 27


@pytest.mark.parametrize("operation", ["add", "link", "unlink", "withdraw"])
@pytest.mark.parametrize("changed", [False, True], ids=["current", "changed"])
def test_expired_evidence_submission_restores_fields_on_the_original_revision(
    world, operation, changed
):
    stored = evidence.add_files(world)[0]
    linked = evidence.link_record(world)
    evidence.finished(world)
    url = evidence.route_url(world, operation, stored=stored, row=linked)
    user = world.lead if operation == "withdraw" else world.tech
    first = browser_for(user)
    fields = PostedControls(first.get(url)).values
    original_revision = evidence.rev(world)
    assert int(fields["expected_revision"]) == original_revision
    values = evidence.posted(world, operation)
    values.pop("expected_revision")
    if operation == "link":
        values["identifier_scheme"] = "dispatch register"
        values["system"] = str(values["system"])
    end_open(user)
    expired = first.post(url, {**fields, **values}, HTTP_X_VR_FORM="true")
    assert expired.status_code == 401 and expired.json()["kept"]
    draft = KeptDraft.objects.get(user=user)
    typed = {name: value for name, value in values.items() if name != "files"}
    assert all(draft.values.get(name) == value for name, value in typed.items())
    if operation == "add":
        assert draft.values == typed
    assert draft.revision == evidence.rev(world) == original_revision

    if changed:
        second = browser_for(world.lead2)
        if operation in ("withdraw", "unlink"):
            other_url = url
            other_input = {"reason": "Another colleague completed this review."}
        else:
            other_url = reverse(
                "nonconformance:capa-action-verify", args=[world.capa.pk, world.action.pk]
            )
            other_input = {
                "confirm_username": world.lead2.username,
                "confirm_password": people.PASSWORD,
                "result": "verified",
                "note": "Evidence reviewed.",
            }
        other_fields = PostedControls(second.get(other_url)).values
        assert second.post(other_url, {**other_fields, **other_input}).status_code == 302

    first.force_login(user)
    restored = first.get(url)
    controls = PostedControls(restored).values
    assert controls["expected_revision"] == fields["expected_revision"]
    assert all(controls[name] == value for name, value in typed.items())
    assert (typing.CHANGED in restored.text) is changed
    if operation == "add":
        assert controls["files"] == "" and "files-previous" not in controls
        controls["files"] = [evidence.upload("selected-again.txt")]
    before = evidence.rev(world)
    response = first.post(url, controls)
    if changed:
        assert response.status_code == 200
        assert response.context["form"].non_field_errors()
        assert all(PostedControls(response).values[name] == value for name, value in typed.items())
        assert evidence.rev(world) == before == original_revision + 1
    else:
        assert response.status_code == 302
        assert evidence.rev(world) == original_revision + 1


def test_closed_capa_notice_accounts_for_evidence_withdrawal(ctx, lis, client):
    evidence.closable(ctx)
    evidence.close(ctx)
    stored = CapaEvidenceFile.objects.get(action=ctx.action)
    client.force_login(ctx.lead2)
    detail = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
    address = evidence.route_url(ctx, "withdraw", stored=stored)
    assert address in evidence.main(detail)
    fields = PostedControls(client.get(address)).values
    response = client.post(address, {**fields, "reason": "Duplicate training sheet."})
    assert response.status_code == 302
    stored.refresh_from_db()
    assert stored.withdrawn_by == ctx.lead2
    assert evidence.cur(ctx).is_closed
    assert "This CAPA is closed and does not change." not in evidence.main(detail)


@pytest.mark.parametrize("unreadable_digest", ["", "unknown"], ids=["blank", "invalid"])
def test_signed_evidence_file_shape_requires_a_readable_sha256(unreadable_digest):
    file = {
        "id": 1,
        "description": "Courier handover",
        "name": "receipt.txt",
        "size": 7,
        "sha256": sha256(b"receipt").hexdigest(),
        "withdrawn": False,
    }
    facts = {"files": [file], "records": []}
    assert signing._shaped(facts, signing.EVIDENCE)
    assert not signing._shaped(
        {
            **facts,
            "files": [{**file, "sha256": unreadable_digest}],
        },
        signing.EVIDENCE,
    )


def test_a_second_closing_records_a_later_withdrawal_and_keeps_the_first_signature(ctx, lis):
    evidence.closable(ctx)
    stored = CapaEvidenceFile.objects.get(action=ctx.action)
    plan.close(ctx)
    [first] = capa_selectors.closings(plan.cur(ctx))
    assert first.intact
    evidence.withdraw(ctx, stored, reason="Superseded by the final copy.")
    plan.reopen(ctx)
    plan.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    plan.check(ctx)
    plan.close(ctx)
    later, earlier = capa_selectors.closings(plan.cur(ctx))
    assert [later.number, earlier.number] == [2, 1]
    assert earlier.intact and later.intact
    assert earlier.sign_off.checksum == first.sign_off.checksum
    assert earlier.signed == first.signed
    for closing, expected in ((earlier, False), (later, True)):
        items = {item["id"]: item["evidence"] for item in closing.signed["actions"]}
        assert set(items) == {ctx.action.pk, ctx.second.pk}
        [recorded] = items[ctx.action.pk]["files"]
        assert recorded["sha256"] == stored.sha256 and recorded["withdrawn"] is expected


def test_seed_repetition_and_reset_restore_courier_evidence(client, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    stream = StringIO()

    def evidence_rows():
        [stored] = CapaEvidenceFile.objects.select_related("blob", "action__capa")
        [linked] = CapaEvidenceLink.objects.select_related("link")
        assert stored.action.capa == Capa.objects.order_by("pk").first()
        assert stored.action.state == "verified"
        assert linked.action_id == stored.action_id
        assert stored.withdrawn_at is None and linked.removed_at is None
        assert sha256(bytes(stored.blob.data)).hexdigest() == stored.sha256
        assert stored.size == len(bytes(stored.blob.data))
        assert linked.link.identifier == "SHP-TEST-000117"
        assert AuditEvent.objects.filter(action="capa_action.evidence_added").count() == 1
        assert AuditEvent.objects.filter(action="capa_action.record_linked").count() == 1
        return stored, linked

    call_command("seed_demo", verbosity=0, stdout=stream)
    stored, link = evidence_rows()
    client.force_login(stored.added_by)
    response = client.get(
        reverse("nonconformance:capa-evidence-download", args=[stored.action.capa_id, stored.pk])
    )
    assert response.status_code == 200 and CapaEvidenceDownload.objects.count() == 1
    call_command("seed_demo", verbosity=0, stdout=stream)
    same_file, same_link = evidence_rows()
    assert (same_file.added_at, same_link.added_at) == (stored.added_at, link.added_at)
    assert CapaEvidenceDownload.objects.count() == 1
    call_command("reset_demo", interactive=False, verbosity=0, stdout=stream)
    reset_file, _ = evidence_rows()
    assert reset_file.action.capa.number == "CAPA-000001"
    assert not CapaEvidenceDownload.objects.exists()


@pytest.mark.parametrize("operation", ["add", "link", "unlink", "withdraw"])
def test_verification_from_before_an_evidence_change_keeps_the_action_waiting(ctx, lis, operation):
    evidence.opened(ctx)
    [file] = evidence.add_files(ctx)
    row = evidence.link_record(ctx)
    evidence.finished(ctx)
    verifier = Client()
    verifier.force_login(ctx.agent)
    verify_url = reverse("nonconformance:capa-action-verify", args=[ctx.capa.pk, ctx.action.pk])
    drawn = verifier.get(verify_url)
    assert drawn.status_code == 200

    contributor = Client()
    contributor.force_login(ctx.lead)
    edit_url = evidence.route_url(ctx, operation, row=row, stored=file)
    edit = contributor.get(edit_url)
    assert edit.status_code == 200
    _, values = evidence.forms_of(ctx)[operation]
    saved = contributor.post(edit_url, {**hidden(edit), **values})
    assert saved.status_code == 302
    revision = plan.rev(ctx)
    assert revision == int(hidden(drawn)["expected_revision"]) + 1

    note = "Reviewed the supporting records from the morning shift."
    response = verifier.post(verify_url, {**hidden(drawn), "result": "verified", "note": note})
    assert response.status_code == 200
    assert capa_services.STALE in response.context["form"].non_field_errors()
    assert response.context["form"]["note"].value() == note
    assert plan.fresh(ctx.action).state == CapaActionState.DONE
    assert plan.rev(ctx) == revision


@pytest.mark.parametrize("transition", ["done", "verified", "returned", "edited", "removed"])
def test_open_evidence_form_refuses_a_later_action_transition(ctx, lis, transition):
    evidence.opened(ctx)
    if transition in ("verified", "returned"):
        evidence.finished(ctx)
    contributor = Client()
    contributor.force_login(ctx.tech)
    add_url = evidence.route_url(ctx, "add")
    drawn = contributor.get(add_url)
    assert drawn.status_code == 200
    owner = Client()
    owner.force_login(ctx.agent)
    name, values = {
        "done": ("done", {"note": "Added a training log."}),
        "verified": ("verify", {"result": "verified", "note": "Reviewed."}),
        "returned": ("verify", {"result": "not_verified", "note": "Use current checklist."}),
        "removed": ("remove", {"reason": "Already covered by the team training."}),
        "edited": (
            "edit",
            {
                "kind": ctx.action.kind,
                "description": "Repeat the check on the next shift.",
                "owner": ctx.helper.pk,
                "due_on": ctx.action.due_on.isoformat(),
                "done_when": ctx.action.done_when,
                "reason": "Cover the second shift as well.",
            },
        ),
    }[transition]
    other_url = reverse(f"nonconformance:capa-action-{name}", args=[ctx.capa.pk, ctx.action.pk])
    other = owner.get(other_url)
    assert other.status_code == 200
    if name == "verify":
        values.update(confirm_username=ctx.agent.username, confirm_password=people.PASSWORD)
    saved = owner.post(other_url, {**hidden(other), **values})
    assert saved.status_code == 302
    revision = plan.rev(ctx)
    assert revision == int(hidden(drawn)["expected_revision"]) + 1
    field, values = evidence.forms_of(ctx)["add"]
    refused = contributor.post(add_url, {**hidden(drawn), **values})
    assert refused.status_code == 200
    assert capa_services.STALE in refused.context["form"].non_field_errors()
    assert refused.context["form"][field].value() == values[field]
    assert not CapaEvidenceFile.objects.filter(action=ctx.action).exists()
    assert plan.rev(ctx) == revision


def _while_first_is_uncommitted(first, second):
    """Finish the first edit inside an outer transaction and observe the second waiting for it."""
    worker_pid = Queue()

    def run_second():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                worker_pid.put(cursor.fetchone()[0])
            return second()
        except ValidationError as error:
            return error
        finally:
            connections.close_all()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            first()
            result = pool.submit(run_second)
            pid = worker_pid.get(timeout=10)
            deadline = monotonic() + 10
            while True:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                if cursor.fetchone()[0]:
                    break
                assert not result.done(), "The second edit finished before the first committed"
                assert monotonic() < deadline, "PostgreSQL did not report the edit waiting"
                sleep(0.01)
        return result.result(timeout=20)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["add", "verify", "remove", "close", "reopen"])
def test_evidence_writer_waits_for_other_work_and_requires_the_new_revision(ctx, lis, change):
    if change in ("close", "reopen"):
        evidence.closable(ctx)
        file = CapaEvidenceFile.objects.get(action=ctx.action)
        if change == "reopen":
            plan.close(ctx)
        revision = plan.rev(ctx)

        def first():
            return plan.close(ctx) if change == "close" else plan.reopen(ctx)

        def second():
            return evidence.withdraw(ctx, file, ctx.lead, revision=revision)
    else:
        evidence.opened(ctx)
        if change == "verify":
            evidence.finished(ctx)
        revision = plan.rev(ctx)

        def first():
            if change == "add":
                return evidence.add_files(ctx, ctx.agent, description="Morning shift evidence")
            if change == "verify":
                return plan.verify(ctx)
            return capa_services.remove_action(
                actor=ctx.agent,
                capa=ctx.capa,
                expected_revision=revision,
                action=ctx.action,
                reason="Training recorded separately.",
            )

        def second():
            return evidence.add_files(
                ctx, ctx.tech, description="Night shift evidence", revision=revision
            )

    refused = _while_first_is_uncommitted(first, second)
    assert isinstance(refused, ValidationError)
    assert refused.messages == [capa_services.STALE]
    assert plan.rev(ctx) == revision + 1
    assert not CapaEvidenceFile.objects.filter(
        action=ctx.action, description="Night shift evidence"
    ).exists()
    if change == "add":
        assert CapaEvidenceFile.objects.filter(action=ctx.action).count() == 1
    if change in ("close", "reopen"):
        assert plan.fresh(file).withdrawn_at is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("record_kind", ["capa", "nc"])
@pytest.mark.parametrize("edit", ["system", "label"])
@pytest.mark.parametrize("first", ["sign", "rename"])
def test_closing_serializes_a_shared_record_edit(ctx, lis, plain_ticket, record_kind, edit, first):
    if record_kind == "capa":
        evidence.closable(ctx)
        record = plan.cur(ctx)
        link = CapaEvidenceLink.objects.get(action=ctx.action).link
        service = capa_services
    else:
        nc = NcKind(ctx, plain_ticket)
        record = nc.record()
        link = nc.external.link
        service = services
    digest = signing.facts_digest(service.closing_facts(record), ctx.lead2)
    original = lis.name if edit == "system" else link.display_label
    replacement = "Revised laboratory catalogue" if edit == "system" else "Revised shipment record"

    def rename():
        if edit == "system":
            return link_services.update_system(
                actor=ctx.admin,
                system_id=lis.pk,
                expected_revision=lis.revision,
                reason="Adopted the current name.",
                name=replacement,
            )
        return link_services.update_link(
            actor=ctx.tech,
            link_id=link.pk,
            expected_revision=link.revision,
            display_label=replacement,
            reason="Adopted the current label.",
        )

    def close():
        return service.close(
            actor=ctx.lead2,
            **{record_kind: record},
            expected_revision=record.revision,
            shown_digest=digest,
            note="Compared the supporting records.",
        )

    def displayed_value(facts):
        if record_kind == "capa":
            action = next(item for item in facts["actions"] if item["id"] == ctx.action.pk)
            [linked] = action["evidence"]["records"]
        else:
            [linked] = facts["records"]
        return linked[edit]

    if first == "sign":
        changed = _while_first_is_uncommitted(close, rename)
        assert not isinstance(changed, ValidationError)
        closing = plan.fresh(record).closings.get()
        signed = signoffs.signed(SignOff.objects.get(pk=closing.sign_off_id))["record"]
        assert displayed_value(signed) == original
    else:
        refused = _while_first_is_uncommitted(rename, close)
        assert isinstance(refused, ValidationError)
        assert refused.messages == [signing.SIGNED_CHANGED]
        assert not plan.fresh(record).closings.exists()
    assert displayed_value(service.closing_facts(record)) == replacement


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("carrier", ["organization", "nonconformance"])
@pytest.mark.parametrize("first", ["sign", "link"])
def test_reusing_evidence_on_another_record_takes_turns_with_signing(
    ctx, lis, clinic, carrier, first
):
    evidence.closable(ctx)
    record = plan.cur(ctx)
    carried = CapaEvidenceLink.objects.get(action=ctx.action).link
    shown = signing.facts_digest(capa_services.closing_facts(record), ctx.lead2)
    values = {
        "system": lis,
        "record_type": carried.record_type,
        "identifier": carried.identifier,
        "display_label": carried.display_label,
    }
    if carrier == "organization":

        def share():
            attachment, created = link_services.add_link(
                actor=ctx.tech, client_id=clinic.pk, **values
            )
            assert not created
            return attachment
    else:
        nc = plan.make_nc(ctx)

        def share():
            return services.link_record(
                reason="Include the record reviewed.",
                actor=ctx.agent,
                nc=nc,
                expected_revision=nc.revision,
                role="reviewed",
                **values,
            )

    def sign():
        return capa_services.close(
            actor=ctx.lead2,
            capa=record,
            expected_revision=record.revision,
            note="Reviewed the cross-references.",
            shown_digest=shown,
        )

    if first == "sign":
        shared = _while_first_is_uncommitted(sign, share)
        assert shared.link_id == carried.pk
    else:
        closed = _while_first_is_uncommitted(share, sign)
        assert closed.is_closed
    assert record.closings.count() == 1


def test_capa_owner_reassigned_while_evidence_form_is_open(world):
    contributor = Client()
    contributor.force_login(world.agent)
    add_url = evidence.route_url(world, "add")
    opened = contributor.get(add_url)
    assert opened.status_code == 200
    supervisor = Client()
    supervisor.force_login(world.lead)
    owner_url = reverse("nonconformance:capa-owner", args=[world.capa.pk])
    owner_form = supervisor.get(owner_url)
    assert (
        supervisor.post(
            owner_url,
            {**hidden(owner_form), "owner": world.helper.pk, "reason": "Change of shift."},
        ).status_code
        == 302
    )
    description = "Morning handover completed."
    saved = contributor.post(
        add_url,
        {
            "reason": "Preserve the supporting evidence.",
            **hidden(opened),
            "description": description,
            "files": [evidence.upload()],
        },
    )
    assert saved.status_code == 200
    assert capa_services.STALE in saved.context["form"].non_field_errors()
    assert saved.context["form"]["description"].value() == description
    assert not CapaEvidenceFile.objects.filter(action=world.action).exists()


def test_withdrawal_form_after_a_supervisor_changes_roles(client, world):
    [file] = evidence.add_files(world)
    client.force_login(world.lead)
    url = evidence.route_url(world, "withdraw", stored=file)
    drawn = client.get(url)
    assert drawn.status_code == 200
    revision = plan.rev(world)
    world.lead.groups.set([Group.objects.get(name="technical")])
    result = client.post(url, {**hidden(drawn), "reason": "Reviewing the scan."})
    assert result.status_code in (302, 403)
    if result.status_code == 302:
        assert result.url.startswith(reverse("account_login"))
    assert plan.rev(world) == revision and plan.fresh(file).withdrawn_at is None


@pytest.mark.parametrize("status_change", ["close", "reopen"])
def test_file_form_across_a_change_in_closing_status(client, ctx, lis, status_change):
    evidence.closable(ctx)
    if status_change == "reopen":
        plan.close(ctx)
    file = CapaEvidenceFile.objects.get(action=ctx.action)
    client.force_login(ctx.lead)
    url = evidence.route_url(ctx, "withdraw", stored=file)
    drawn = client.get(url)
    assert drawn.status_code == 200
    if status_change == "close":
        plan.close(ctx)
    else:
        plan.reopen(ctx)
    reason = "Duplicate of the signed log."
    submitted = client.post(url, {**hidden(drawn), "reason": reason})
    assert submitted.status_code == 200
    assert capa_services.STALE in submitted.context["form"].non_field_errors()
    assert submitted.context["form"]["reason"].value() == reason
    assert plan.fresh(file).withdrawn_at is None


def test_evidence_audit_values_keep_reasons_in_the_reason_column(world):
    [file] = evidence.add_files(world)
    row = evidence.link_record(world)
    remove_reason, withdraw_reason = "Duplicate shipment entry.", "Duplicate courier scan."
    evidence.unlink(world, row, reason=remove_reason)
    evidence.withdraw(world, file, reason=withdraw_reason)
    actions = {
        "capa_action.evidence_added": "Document the completed work.",
        "capa_action.record_linked": "Include the supporting record.",
        "capa_action.record_unlinked": remove_reason,
        "capa_action.evidence_withdrawn": withdraw_reason,
    }
    events = AuditEvent.objects.filter(action__in=actions, object_id=str(world.action.pk))
    assert events.count() == 4
    for event in events:
        assert event.reason == actions[event.action]
        values = json.dumps([event.before, event.after])
        for free_text in (
            remove_reason,
            withdraw_reason,
            file.original_name,
            file.description,
            row.link.identifier,
            row.link.display_label,
        ):
            assert free_text not in values
