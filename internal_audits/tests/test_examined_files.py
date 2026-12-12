"""Files kept on an internal audit: adding (inspected, checksummed, only while in progress), the
download by each staff role and its record, withdrawal by a supervisor at any time, who reads who
downloaded, and what the change history keeps of a file. Synthetic data only."""

import hashlib

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, transaction
from django.http import Http404
from django.urls import reverse

from attachments import scanning
from attachments.inspection import inspect_bytes
from attachments.models import ScanRequest
from core.models import AuditEvent
from internal_audits import services
from internal_audits.models import AuditFile, AuditFileBlob, AuditFileDownload
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_examined import refused
from internal_audits.tests.test_pages import form_inputs, main, text, url

pytestmark = pytest.mark.django_db

LOG = b"08:00 balance ok\n09:00 balance ok\n"
NAME = "balance-log-SECRETNAME.txt"
DESCRIPTION = "Balance log DESCSECRET for March"


def log_file(name=NAME, data=LOG):
    return inspect_bytes(name, data)


def add(actor, audit, description=DESCRIPTION, files=None):
    return go(
        services.add_files,
        actor,
        audit,
        description=description,
        files=files if files is not None else [log_file()],
        reason="Keep the supporting evidence.",
    )


def withdraw(actor, audit, audit_file, reason="Names a patient."):
    return go(services.withdraw_file, actor, audit, audit_file=audit_file, reason=reason)


def file_events(audit):
    return AuditEvent.objects.filter(
        object_type="internal_audits.audit",
        object_id=str(audit.pk),
        action__startswith="internal_audit.file_",
    )


@pytest.fixture
def stored(running, aud):
    (audit_file,) = add(aud, running)
    return audit_file


def download_url(audit, audit_file):
    return url("file-download", audit.pk, audit_file.pk)


# --- 6. adding ----------------------------------------------------------------------------------


class TestAdding:
    def test_a_file_is_stored_inspected_with_its_checksum_and_bytes(self, running, aud):
        before = fresh(running).revision
        (audit_file,) = add(aud, running)
        assert audit_file.sha256 == hashlib.sha256(LOG).hexdigest()
        assert audit_file.size == len(LOG)
        assert audit_file.extension == "txt" and audit_file.content_type
        assert audit_file.description == DESCRIPTION and audit_file.added_by == aud
        assert audit_file.original_name == NAME
        assert bytes(AuditFileBlob.objects.get(file=audit_file).data) == LOG
        assert fresh(running).revision == before + 1

    def test_several_files_are_one_change_with_one_event_each(self, running, aud):
        before = fresh(running).revision
        files = add(aud, running, files=[log_file("a.txt"), log_file("b.txt", b"other log\n")])
        assert len(files) == 2
        assert fresh(running).revision == before + 1
        assert file_events(running).count() == 2

    def test_an_event_keeps_ids_size_type_and_checksum_never_names(self, running, aud, stored):
        (event,) = file_events(running)
        assert event.action == "internal_audit.file_added"
        assert event.after == {
            "file_id": stored.pk,
            "size": len(LOG),
            "content_type": stored.content_type,
            "sha256": stored.sha256,
        }
        for text_ in (str(event.before), str(event.after), event.reason):
            assert "SECRETNAME" not in text_ and "DESCSECRET" not in text_

    def test_a_description_and_a_file_are_required(self, running, aud):
        assert "description" in refused(ValidationError, add, aud, running, "").message_dict
        assert "description" in refused(ValidationError, add, aud, running, "x" * 201).message_dict
        assert "files" in refused(ValidationError, add, aud, running, files=[]).message_dict
        assert not AuditFile.objects.exists()

    def test_the_bytes_are_inspected_again_on_the_way_in(self, running, aud):
        from dataclasses import replace

        forged = replace(log_file(), size=999, sha256="0" * 64)
        (audit_file,) = add(aud, running, files=[forged])
        assert audit_file.size == len(LOG)
        assert audit_file.sha256 == hashlib.sha256(LOG).hexdigest()

    @pytest.mark.parametrize(
        "who", ["aud2", "sup2", "tech", "manager", "agent", "no_role", "portal"]
    )
    def test_nobody_but_a_named_auditor_adds(self, running, request, who):
        refused(PermissionDenied, add, request.getfixturevalue(who), running)
        assert not AuditFile.objects.exists()

    def test_a_planned_a_reported_and_a_closed_audit_take_none(
        self, planned_audit, reported_audit, closed_audit, sup
    ):
        for audit in (planned_audit, reported_audit, closed_audit):
            before = AuditFile.objects.filter(audit=audit).count()
            assert refused(ValidationError, add, sup, audit).messages
            assert AuditFile.objects.filter(audit=audit).count() == before

    def test_a_stale_revision_is_refused(self, running, aud):
        error = refused(
            ValidationError,
            services.add_files,
            actor=aud,
            audit=running,
            expected_revision=fresh(running).revision - 1,
            description="x",
            files=[log_file()],
        )
        assert services.STALE in error.messages

    def test_the_form_stores_an_uploaded_file(self, client, running, aud):
        client.force_login(aud)
        page = client.get(url("files-add", running.pk))
        assert page.status_code == 200 and 'enctype="multipart/form-data"' in text(page)
        response = client.post(
            url("files-add", running.pk),
            {
                **form_inputs(page),
                "description": DESCRIPTION,
                "files": [SimpleUploadedFile("a.txt", LOG), SimpleUploadedFile("b.txt", LOG)],
            },
        )
        assert response.status_code == 302
        assert AuditFile.objects.filter(audit=running).count() == 2

    def test_the_form_refuses_a_file_that_is_not_accepted(self, client, running, aud):
        client.force_login(aud)
        drawn = form_inputs(client.get(url("files-add", running.pk)))
        response = client.post(
            url("files-add", running.pk),
            {**drawn, "description": "x", "files": [SimpleUploadedFile("run.exe", b"MZ\x00\x00")]},
        )
        assert response.status_code == 200
        assert not AuditFile.objects.exists()


# --- 6. downloading -----------------------------------------------------------------------------


@pytest.fixture
def staff(make_user):
    return {
        "supervisor": make_user("dl_sup", "supervisor"),
        "client_services": make_user("dl_agent", "client_services"),
        "account_manager": make_user("dl_manager", "account_manager"),
        "technical": make_user("dl_tech", "technical"),
        "admin": make_user("dl_admin", "admin"),
    }


class TestDownloading:
    @pytest.mark.parametrize(
        "role", ["supervisor", "client_services", "account_manager", "technical", "admin"]
    )
    def test_every_staff_role_downloads_with_a_generated_name(
        self, client, running, stored, staff, role
    ):
        client.force_login(staff[role])
        response = client.get(download_url(running, stored))
        assert response.status_code == 200
        assert response.content == LOG
        assert response["Content-Disposition"] == (
            f'attachment; filename="{running.number}-file-{stored.pk}.txt"'
        )
        assert stored.download_name == f"{running.number}-file-{stored.pk}.txt"
        assert "SECRETNAME" not in response["Content-Disposition"]
        assert response["X-Content-Type-Options"] == "nosniff"
        assert "no-store" in response["Cache-Control"]
        assert response["Content-Length"] == str(len(LOG))

    def test_each_download_is_recorded_with_who_which_file_and_the_request(
        self, client, running, stored, tech, sup
    ):
        client.force_login(tech)
        first = client.get(download_url(running, stored))
        client.force_login(sup)
        second = client.get(download_url(running, stored))
        rows = list(AuditFileDownload.objects.order_by("id"))
        assert [row.account_id for row in rows] == [tech.pk, sup.pk]
        assert {row.file_id for row in rows} == {stored.pk}
        assert {row.audit_id for row in rows} == {running.pk}
        assert [row.request_ref for row in rows] == [first["X-Request-ID"], second["X-Request-ID"]]
        assert all(row.request_ref and row.occurred_at for row in rows)

    def test_hold_preserves_report_facts_and_withdrawal(self, client, running, aud, sup, settings):
        settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
        clean, held = add(aud, running, files=[log_file(), log_file("other.txt", b"other")])
        before = services.report_facts(fresh(running), sup)
        client.force_login(sup)
        page = main(client.get(url("detail", running.pk)))
        assert "Awaiting scan" in page
        for file in clean, held:
            assert f'href="{download_url(running, file)}"' not in page
            assert client.get(download_url(running, file)).status_code == 403
        requests = ScanRequest.objects.filter(source=AuditFile._meta.label_lower)
        scanning.complete(requests.get(object_id=clean.pk))
        scanning.complete(requests.get(object_id=held.pk), reason="detected")
        assert services.report_facts(fresh(running), sup) == before
        form = main(client.get(url("file-withdraw", running.pk, held.pk)))
        assert "Quarantined" in form and "The scanner detected a threat." in form
        withdraw(sup, running, held, "Wrong log.")
        page = main(client.get(url("detail", running.pk)))
        assert "Scanned (clean)" in page and f'href="{download_url(running, clean)}"' in page
        assert "Quarantined" in page and "The scanner detected a threat." in page
        assert "other.txt" in page and f'href="{download_url(running, held)}"' not in page
        assert client.get(download_url(running, held)).status_code == 403
        assert client.get(download_url(running, clean)).content == LOG
        assert AuditFileDownload.objects.get().file_id == clean.pk

    def test_the_download_is_get_only(self, client, running, stored, sup):
        client.force_login(sup)
        assert client.post(download_url(running, stored), {}).status_code == 405
        assert not AuditFileDownload.objects.exists()

    def test_a_withdrawn_file_downloads_for_supervisors_only(
        self, client, running, stored, sup, admin, aud, tech
    ):
        withdraw(sup, running, stored)
        for who in (aud, tech):
            client.force_login(who)
            assert client.get(download_url(running, stored)).status_code == 403
        assert not AuditFileDownload.objects.exists()
        for who in (sup, admin):
            client.force_login(who)
            response = client.get(download_url(running, stored))
            assert response.status_code == 200 and response.content == LOG
        assert AuditFileDownload.objects.count() == 2

    def test_a_refused_or_missing_download_leaves_no_record(
        self, client, running, stored, make_audit, sup, no_role, portal
    ):
        other = make_audit()
        client.force_login(sup)
        assert client.get(download_url(other, stored)).status_code == 404
        assert client.get(url("file-download", running.pk, stored.pk + 999)).status_code == 404
        for who in (no_role, portal):
            client.force_login(who)
            assert client.get(download_url(running, stored)).status_code in (403, 404)
        client.logout()
        assert client.get(download_url(running, stored)).status_code == 302
        assert not AuditFileDownload.objects.exists()

    def test_a_download_whose_record_cannot_be_written_is_not_sent(
        self, client, running, stored, tech, monkeypatch
    ):
        def fail(*args, **kwargs):
            raise DatabaseError("cannot write")

        monkeypatch.setattr(AuditFileDownload.objects, "bulk_create", fail)
        client.raise_request_exception = False
        client.force_login(tech)
        response = client.get(download_url(running, stored))
        assert response.status_code == 500
        assert LOG not in response.content
        assert not AuditFileDownload.objects.exists()


# --- 6. withdrawing -----------------------------------------------------------------------------


class TestWithdrawing:
    def test_a_supervisor_withdraws_with_a_reason_and_the_file_stays(self, running, sup, stored):
        before = fresh(running).revision
        row = withdraw(sup, running, stored)
        kept = fresh(stored)
        assert kept.withdrawn_by == sup and kept.withdrawn_at and kept.is_withdrawn
        assert kept.withdrawal_reason == "Names a patient." and row.pk == kept.pk
        assert AuditFileBlob.objects.filter(file=stored).exists()
        assert fresh(running).revision == before + 1
        event = file_events(running).get(action="internal_audit.file_withdrawn")
        assert event.reason == "Names a patient."
        assert event.before["withdrawn"] is False and event.after["withdrawn"] is True
        assert "SECRETNAME" not in str(event.before) + str(event.after)

    def test_a_reason_is_required(self, running, sup, stored):
        for reason in ("", "  "):
            assert refused(ValidationError, withdraw, sup, running, stored, reason).messages
        assert fresh(stored).withdrawn_at is None

    def test_only_a_supervisor_withdraws(self, running, aud, sup2, tech, stored, make_user):
        lead_without_role = running  # the lead is a supervisor; an auditor who is not is refused
        assert lead_without_role
        for who in (aud, tech, make_user("dl_manager2", "account_manager")):
            refused(PermissionDenied, withdraw, who, running, stored)
        assert fresh(stored).withdrawn_at is None
        withdraw(sup2, running, stored)  # any supervisor, named on the audit or not

    def test_it_is_withdrawn_once_only(self, running, sup, stored):
        withdraw(sup, running, stored)
        error = refused(ValidationError, withdraw, sup, running, stored, "Again.")
        assert "This file was already withdrawn." in error.messages
        assert fresh(stored).withdrawal_reason == "Names a patient."

    def test_a_file_of_another_audit_is_not_found(self, running, sup, stored, make_audit):
        refused(Http404, withdraw, sup, make_audit(), stored)
        refused(Http404, go, services.withdraw_file, sup, running, audit_file=10**9, reason="x")

    def test_it_is_withdrawn_after_the_report_and_after_closing(
        self, reported_audit, closed_audit, sup
    ):
        # reported_audit and closed_audit are the one audit at two moments
        assert closed_audit.pk == reported_audit.pk
        (audit_file,) = AuditFile.objects.filter(audit=closed_audit)
        before = fresh(closed_audit).revision
        withdraw(sup, closed_audit, audit_file)
        assert fresh(audit_file).withdrawn_at is not None
        assert fresh(closed_audit).revision == before + 1

    def test_it_is_withdrawn_after_the_report_is_signed(self, reported_audit, sup):
        assert reported_audit.status == "reported"
        (audit_file,) = AuditFile.objects.filter(audit=reported_audit)
        withdraw(sup, reported_audit, audit_file)
        assert fresh(audit_file).is_withdrawn

    def test_the_withdraw_form_is_for_supervisors(self, client, running, stored, aud, sup):
        address = url("file-withdraw", running.pk, stored.pk)
        client.force_login(aud)
        assert client.get(address).status_code == 403
        assert client.post(address, {"reason": "x"}).status_code == 403
        assert fresh(stored).withdrawn_at is None
        client.force_login(sup)
        drawn = form_inputs(client.get(address))
        response = client.post(address, {**drawn, "reason": "Names a patient."})
        assert response.status_code == 302
        assert fresh(stored).withdrawal_reason == "Names a patient."

    def test_the_form_works_after_the_report(self, client, reported_audit, sup):
        (audit_file,) = AuditFile.objects.filter(audit=reported_audit)
        address = url("file-withdraw", reported_audit.pk, audit_file.pk)
        client.force_login(sup)
        page = client.get(address)
        assert page.status_code == 200
        response = client.post(address, {**form_inputs(page), "reason": "Names a patient."})
        assert response.status_code == 302 and fresh(audit_file).is_withdrawn

    def test_a_withdrawn_file_is_not_offered_for_withdrawal_again(
        self, client, running, stored, sup
    ):
        withdraw(sup, running, stored)
        client.force_login(sup)
        assert client.get(url("file-withdraw", running.pk, stored.pk)).status_code in (200, 302)
        page = main(client.get(url("detail", running.pk)))
        assert url("file-withdraw", running.pk, stored.pk) not in page


# --- the audit page -----------------------------------------------------------------------------


class TestPage:
    def test_the_panel_names_the_file_and_offers_download_to_every_staff_role(
        self, client, running, stored, tech, sup
    ):
        client.force_login(tech)
        page = main(client.get(url("detail", running.pk)))
        assert NAME in page and DESCRIPTION in page
        assert download_url(running, stored) in page
        assert url("file-withdraw", running.pk, stored.pk) not in page
        assert url("file-downloads", running.pk) not in page
        client.force_login(sup)
        page = main(client.get(url("detail", running.pk)))
        assert url("file-withdraw", running.pk, stored.pk) in page
        assert url("file-downloads", running.pk) in page

    def test_a_withdrawn_file_is_labelled_and_not_linked_for_other_staff(
        self, client, running, stored, sup, tech
    ):
        withdraw(sup, running, stored, "Names a patient REASONTEXT.")
        client.force_login(tech)
        page = main(client.get(url("detail", running.pk)))
        assert "Withdrawn" in page and "REASONTEXT" in page
        assert download_url(running, stored) not in page
        client.force_login(sup)
        assert download_url(running, stored) in main(client.get(url("detail", running.pk)))

    def test_the_history_names_a_file_as_the_panel_does(self, client, running, stored, tech):
        client.force_login(tech)
        page = text(client.get(url("detail", running.pk)))
        start = page.index('id="history-heading"')
        assert "File added" in page[start:] and NAME in page[start:]

    def test_a_file_only_shows_add_controls_to_an_auditor(self, client, running, aud, tech):
        client.force_login(aud)
        assert url("files-add", running.pk) in main(client.get(url("detail", running.pk)))
        client.force_login(tech)
        assert url("files-add", running.pk) not in main(client.get(url("detail", running.pk)))


# --- 6. who downloaded --------------------------------------------------------------------------


class TestDownloadsPage:
    @pytest.mark.parametrize("who", ["sup", "admin"])
    def test_supervisors_read_who_downloaded(self, client, running, stored, request, who, tech):
        client.force_login(tech)
        client.get(download_url(running, stored))
        client.force_login(request.getfixturevalue(who))
        response = client.get(url("file-downloads", running.pk))
        assert response.status_code == 200
        page = main(response)
        assert "tech" in page
        assert len(response.context["page_obj"].object_list) == 1
        assert "no-store" in response["Cache-Control"]
        assert LOG.decode().strip() not in page

    @pytest.mark.parametrize("who", ["aud", "aud2", "tech", "manager", "agent", "sup2x"])
    def test_other_staff_get_403(self, client, running, stored, request, who, make_user):
        user = (
            make_user("sup_two_x", "client_services")
            if who == "sup2x"
            else request.getfixturevalue(who)
        )
        client.force_login(user)
        assert client.get(url("file-downloads", running.pk)).status_code == 403

    @pytest.mark.parametrize("who", ["no_role", "portal"])
    def test_accounts_without_a_staff_role_get_403(self, client, running, request, who):
        client.force_login(request.getfixturevalue(who))
        assert client.get(url("file-downloads", running.pk)).status_code == 403

    def test_anonymous_is_sent_to_sign_in_and_post_is_refused(self, client, running, sup):
        assert client.get(url("file-downloads", running.pk)).status_code == 302
        client.force_login(sup)
        assert client.post(url("file-downloads", running.pk), {}).status_code == 405

    def test_the_pages_of_one_reading_are_drawn_as_of_the_first(
        self, client, running, stored, sup, tech
    ):
        client.force_login(tech)
        for _ in range(27):
            client.get(download_url(running, stored))
        client.force_login(sup)
        first = client.get(url("file-downloads", running.pk))
        assert len(first.context["page_obj"].object_list) == 25
        upto = first.context["request"].GET["upto"] if "request" in first.context else None
        client.force_login(tech)
        client.get(download_url(running, stored))
        client.force_login(sup)
        second = client.get(url("file-downloads", running.pk), {"page": 2, "upto": upto})
        assert len(second.context["page_obj"].object_list) == 2

    def test_an_audit_without_downloads_has_an_empty_page(self, client, running, sup):
        client.force_login(sup)
        response = client.get(url("file-downloads", running.pk))
        assert response.status_code == 200 and response.context["page_obj"].object_list == []

    def test_an_absent_audit_is_not_found(self, client, modules_on, sup):
        client.force_login(sup)
        assert (
            client.get(reverse("internal_audits:file-downloads", args=[10**9])).status_code == 404
        )


# --- 7. what the database keeps of a file -------------------------------------------------------


class TestFileTriggers:
    def test_a_file_cannot_be_deleted_or_changed_and_its_bytes_and_downloads_are_fixed(
        self, client, running, stored, tech
    ):
        client.force_login(tech)
        client.get(download_url(running, stored))
        download = AuditFileDownload.objects.get()
        blob = AuditFileBlob.objects.get(file=stored)
        for statement in (
            lambda: AuditFile.objects.filter(pk=stored.pk).delete(),
            lambda: AuditFile.objects.filter(pk=stored.pk).update(description="Changed"),
            lambda: AuditFile.objects.filter(pk=stored.pk).update(sha256="1" * 64),
            lambda: AuditFileBlob.objects.filter(pk=blob.pk).update(data=b"changed"),
            lambda: AuditFileBlob.objects.filter(pk=blob.pk)._raw_delete(using="default"),
            lambda: AuditFileDownload.objects.filter(pk=download.pk).update(request_ref="x"),
            lambda: AuditFileDownload.objects.filter(pk=download.pk)._raw_delete(using="default"),
        ):
            with pytest.raises(DatabaseError), transaction.atomic():
                statement()
        assert fresh(stored).description == DESCRIPTION
        assert bytes(AuditFileBlob.objects.get(file=stored).data) == LOG

    def test_a_file_is_withdrawn_once_only_at_the_database_too(self, running, stored, sup):
        from django.utils import timezone

        def raw_withdraw(reason):
            AuditFile.objects.filter(pk=stored.pk).update(
                withdrawn_at=timezone.now(), withdrawn_by=sup, withdrawal_reason=reason
            )

        raw_withdraw("First.")
        with pytest.raises(DatabaseError, match="withdrawn once"), transaction.atomic():
            raw_withdraw("Second.")
        assert fresh(stored).withdrawal_reason == "First."

    def test_a_reported_audit_takes_no_new_file_by_raw_insert(self, reported_audit, sup):
        with pytest.raises(DatabaseError, match="takes no new file"), transaction.atomic():
            AuditFile.objects.create(
                audit=reported_audit,
                description="x",
                original_name="x.txt",
                extension="txt",
                content_type="text/plain",
                size=1,
                sha256="0" * 64,
                added_by=sup,
            )
