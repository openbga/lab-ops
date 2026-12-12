"""Files on a nonconformance: who adds, withdraws and downloads them, the record's revision and
history, what the change history keeps, and what the database refuses. Synthetic data only."""

import hashlib

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.urls import reverse

from attachments import scanning
from attachments.inspection import inspect_bytes
from attachments.models import ScanRequest
from core.models import AuditEvent, LabModule
from nonconformance import capa_services, services
from nonconformance.models import (
    FileDownload,
    RecordFile,
    RecordFileBlob,
    Status,
)

pytestmark = pytest.mark.django_db

LOG = b"18:00 4.4 C\n20:00 5.1 C\n22:00 6.3 C\n"


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


def text(response):
    return response.content.decode()


def main(response):
    page = text(response)
    return page[page.index("<main") : page.index("</main>")]


def log_file(name="fridge-log.txt", data=LOG):
    return inspect_bytes(name, data)


@pytest.fixture
def owned(module_on, agent, lead):
    nc = services.raise_nonconformance(
        actor=agent,
        title="Label printer misprints",
        description="Labels on ORD-TEST-000101 were unreadable.",
        source="internal",
        severity="minor",
        area="Accessioning",
    )
    return services.set_owner(
        reason="Assign someone to investigate.",
        actor=lead,
        nc=nc,
        expected_revision=nc.revision,
        owner=agent,
    )


@pytest.fixture
def other(module_on, tech):
    return services.raise_nonconformance(
        actor=tech,
        title="Centrifuge out of balance",
        description="Centrifuge 2 stopped mid-run.",
        source="equipment",
        severity="minor",
    )


def add(actor, nc, description="Printer test page", files=None):
    nc = fresh(nc)
    return services.add_files(
        reason="Support the investigation with evidence.",
        actor=actor,
        nc=nc,
        expected_revision=nc.revision,
        description=description,
        files=files if files is not None else [log_file()],
    )


def withdraw(actor, record_file, reason="Wrong printer's log."):
    nc = fresh(record_file.nonconformance)
    return services.withdraw_file(
        actor=actor,
        nc=nc,
        expected_revision=nc.revision,
        record_file=record_file,
        reason=reason,
    )


def close_record(nc, owner, closer):
    nc = fresh(nc)
    for step in (Status.INVESTIGATING, Status.CORRECTIVE_ACTION, Status.VERIFICATION):
        nc = services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=owner,
            nc=nc,
            expected_revision=nc.revision,
            status=step,
        )
    nc = services.record_impact(
        reason="Document the results review.",
        actor=owner,
        nc=nc,
        expected_revision=nc.revision,
        impact="not_applicable",
        impact_assessment="Labels only; no results concerned.",
        client_notice="",
        client_told_on=None,
        client_told_how="",
        client_told_by=None,
    )
    nc = services.record_effectiveness(
        actor=owner, nc=nc, expected_revision=nc.revision, result="no_action_needed", note="None."
    )
    capa_services.record_no_capa(
        actor=owner,
        nc=nc,
        expected_revision=nc.revision,
        note="No CAPA needed: synthetic example.",
    )
    nc = fresh(nc)
    return services.close(actor=closer, nc=nc, expected_revision=nc.revision, note="Done.")


# ------------------------------------------------------------------------------ adding


class TestAdd:
    def test_the_owner_adds_files_with_their_checksum_and_bytes_apart(self, owned, agent):
        before = owned.revision
        [stored] = add(agent, owned, description="Printer test page")
        assert stored.description == "Printer test page"
        assert stored.original_name == "fridge-log.txt"
        assert stored.size == len(LOG)
        assert stored.sha256 == hashlib.sha256(LOG).hexdigest()
        assert stored.scan_status == "not_scanned"
        assert stored.added_by == agent
        assert bytes(RecordFileBlob.objects.get(file=stored).data) == LOG
        assert fresh(owned).revision == before + 1

    def test_several_files_are_one_change_with_one_event_each(self, owned, agent):
        before = owned.revision
        stored = add(agent, owned, files=[log_file("a.txt"), log_file("b.csv", b"t,c\n1,2\n")])
        assert [item.original_name for item in stored] == ["a.txt", "b.csv"]
        assert {item.description for item in stored} == {"Printer test page"}
        assert fresh(owned).revision == before + 1
        events = AuditEvent.objects.filter(action="nonconformance.file_added")
        assert events.count() == 2

    def test_the_change_history_keeps_no_name_description_or_content(self, owned, agent):
        [stored] = add(agent, owned, description="Shows ORD-TEST-000101")
        event = AuditEvent.objects.get(action="nonconformance.file_added")
        assert event.object_type == "nonconformance.nonconformance"
        assert event.object_id == str(owned.pk)
        assert event.after == {
            "file_id": stored.pk,
            "size": stored.size,
            "content_type": stored.content_type,
            "sha256": stored.sha256,
        }
        dumped = repr((event.before, event.after, event.reason))
        assert "fridge-log" not in dumped and "ORD-TEST" not in dumped and "20:00" not in dumped

    def test_a_supervisor_who_is_not_the_owner_adds_files(self, owned, lead):
        add(lead, owned)
        assert RecordFile.objects.filter(nonconformance=owned).count() == 1

    @pytest.mark.parametrize("who", ["tech", "no_role", "portal"])
    def test_others_are_refused_and_nothing_is_stored(self, owned, who, request):
        with pytest.raises(PermissionDenied):
            add(request.getfixturevalue(who), owned)
        assert not RecordFile.objects.exists()
        assert not RecordFileBlob.objects.exists()

    def test_a_closed_record_takes_no_files(self, owned, agent, lead2):
        close_record(owned, agent, lead2)
        with pytest.raises(ValidationError) as refused:
            add(lead2, owned)
        assert services.CLOSED in refused.value.messages
        assert not RecordFile.objects.exists()

    def test_a_stale_revision_is_refused_and_nothing_is_stored(self, owned, agent, lead):
        drawn = fresh(owned)
        services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=lead,
            nc=drawn,
            expected_revision=drawn.revision,
            status=Status.INVESTIGATING,
        )
        with pytest.raises(ValidationError) as refused:
            services.add_files(
                reason="Support the investigation with evidence.",
                actor=agent,
                nc=drawn,
                expected_revision=drawn.revision,
                description="Late",
                files=[log_file()],
            )
        assert services.STALE in refused.value.messages
        assert not RecordFile.objects.exists()

    @pytest.mark.parametrize(
        ("description", "message"),
        [("", "A description is required."), ("x" * 201, "at most 200 characters")],
    )
    def test_the_description_is_required_and_short(self, owned, agent, description, message):
        with pytest.raises(ValidationError) as refused:
            add(agent, owned, description=description)
        assert message in str(refused.value)
        assert not RecordFile.objects.exists()

    def test_at_least_one_file(self, owned, agent):
        with pytest.raises(ValidationError) as refused:
            add(agent, owned, files=[])
        assert "Choose at least one file." in str(refused.value)
        assert fresh(owned).revision == owned.revision

    def test_files_not_inspected_are_refused(self, owned, agent):
        with pytest.raises(TypeError):
            add(agent, owned, files=[SimpleUploadedFile("a.txt", LOG)])
        assert not RecordFile.objects.exists()

    def test_the_bytes_are_inspected_again_under_the_limits_in_force(self, owned, agent, settings):
        inspected = log_file()
        settings.ATTACHMENT_MAX_FILE_BYTES = 10
        with pytest.raises(ValidationError):
            add(agent, owned, files=[inspected])
        assert not RecordFile.objects.exists()

    def test_more_files_than_the_limit_are_refused(self, owned, agent, settings):
        settings.ATTACHMENT_MAX_FILES = 1
        with pytest.raises(ValidationError):
            add(agent, owned, files=[log_file("a.txt"), log_file("b.txt")])
        assert not RecordFile.objects.exists()

    def test_the_module_switched_off_refuses(self, owned, agent):
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
        with pytest.raises(Http404):
            add(agent, owned)
        assert not RecordFile.objects.exists()

    def test_an_owner_who_lost_every_role_is_refused(self, owned, agent):
        agent.groups.clear()
        with pytest.raises(PermissionDenied):
            add(agent, owned)
        assert not RecordFile.objects.exists()

    def test_a_deactivated_supervisor_is_refused(self, owned, lead):
        type(lead).objects.filter(pk=lead.pk).update(is_active=False)
        with pytest.raises(PermissionDenied):
            add(lead, owned)
        assert not RecordFile.objects.exists()


# ------------------------------------------------------------------------------ withdrawal


class TestWithdraw:
    def test_a_supervisor_withdraws_with_a_reason(self, owned, agent, lead):
        [stored] = add(agent, owned)
        before = fresh(owned).revision
        withdrawn = withdraw(lead, stored, reason="  Shows the wrong printer.  ")
        assert withdrawn.withdrawn_by == lead
        assert withdrawn.withdrawn_at is not None
        assert withdrawn.withdrawal_reason == "Shows the wrong printer."
        assert fresh(owned).revision == before + 1
        event = AuditEvent.objects.get(action="nonconformance.file_withdrawn")
        assert event.reason == "Shows the wrong printer."
        assert event.before["withdrawn"] is False and event.after["withdrawn"] is True
        assert event.after["file_id"] == stored.pk
        assert "fridge-log" not in repr((event.before, event.after))
        assert bytes(RecordFileBlob.objects.get(file=stored).data) == LOG

    def test_the_owner_who_is_no_supervisor_is_refused(self, owned, agent):
        [stored] = add(agent, owned)
        with pytest.raises(PermissionDenied):
            withdraw(agent, stored)
        assert fresh(stored).withdrawn_at is None

    def test_a_supervisor_whose_role_was_removed_is_refused(self, owned, agent, lead):
        [stored] = add(agent, owned)
        lead.groups.set([Group.objects.get_or_create(name="technical")[0]])
        with pytest.raises(PermissionDenied):
            withdraw(lead, stored)
        assert fresh(stored).withdrawn_at is None

    def test_a_reason_is_required(self, owned, agent, lead):
        [stored] = add(agent, owned)
        with pytest.raises(ValidationError):
            withdraw(lead, stored, reason="   ")
        assert fresh(stored).withdrawn_at is None
        assert not AuditEvent.objects.filter(action="nonconformance.file_withdrawn").exists()

    def test_a_file_is_withdrawn_once(self, owned, agent, lead, lead2):
        [stored] = add(agent, owned)
        withdraw(lead, stored)
        with pytest.raises(ValidationError) as refused:
            withdraw(lead2, stored, reason="Again.")
        assert "already withdrawn" in str(refused.value)
        assert fresh(stored).withdrawn_by == lead

    def test_a_closed_record_still_lets_a_supervisor_withdraw(self, owned, agent, lead, lead2):
        [stored] = add(agent, owned)
        close_record(owned, agent, lead2)
        withdraw(lead, stored)
        assert fresh(stored).withdrawn_at is not None
        assert fresh(owned).status == Status.CLOSED

    def test_a_file_of_another_record_is_not_found(self, owned, other, agent, tech, lead):
        [stored] = add(agent, owned)
        target = fresh(other)
        with pytest.raises(Http404):
            services.withdraw_file(
                actor=lead,
                nc=target,
                expected_revision=target.revision,
                record_file=stored,
                reason="Wrong record.",
            )
        assert fresh(stored).withdrawn_at is None

    def test_a_stale_revision_is_refused(self, owned, agent, lead):
        [stored] = add(agent, owned)
        drawn = fresh(owned)
        services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=agent,
            nc=drawn,
            expected_revision=drawn.revision,
            status=Status.INVESTIGATING,
        )
        with pytest.raises(ValidationError) as refused:
            services.withdraw_file(
                actor=lead,
                nc=drawn,
                expected_revision=drawn.revision,
                record_file=stored,
                reason="Late.",
            )
        assert services.STALE in refused.value.messages
        assert fresh(stored).withdrawn_at is None

    def test_a_form_drawn_before_another_withdrawal_is_stale(self, owned, agent, lead, lead2):
        [first, second] = add(agent, owned, files=[log_file("a.txt"), log_file("b.txt")])
        drawn = fresh(owned)
        withdraw(lead, first)
        with pytest.raises(ValidationError) as refused:
            services.withdraw_file(
                actor=lead2,
                nc=drawn,
                expected_revision=drawn.revision,
                record_file=second,
                reason="Late.",
            )
        assert services.STALE in refused.value.messages
        assert fresh(second).withdrawn_at is None


# ------------------------------------------------------------------------------ the database


class TestDatabaseRefuses:
    def refused(self, statement, params):
        with pytest.raises(DatabaseError), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(statement, params)

    def test_changing_or_deleting_a_file(self, owned, agent):
        [stored] = add(agent, owned)
        for column, value in [
            ("description", "Changed"),
            ("original_name", "other.txt"),
            ("sha256", "0" * 64),
            ("size", 1),
            ("nonconformance_id", owned.pk + 1000),
        ]:
            self.refused(
                f"UPDATE nonconformance_recordfile SET {column} = %s WHERE id = %s",
                [value, stored.pk],
            )
        self.refused("DELETE FROM nonconformance_recordfile WHERE id = %s", [stored.pk])

    def test_changing_or_deleting_its_bytes(self, owned, agent):
        [stored] = add(agent, owned)
        self.refused(
            "UPDATE nonconformance_recordfileblob SET data = %s WHERE file_id = %s",
            [b"other", stored.pk],
        )
        self.refused("DELETE FROM nonconformance_recordfileblob WHERE file_id = %s", [stored.pk])

    def test_a_withdrawal_is_once_and_complete(self, owned, agent, lead):
        [stored] = add(agent, owned)
        withdrawn = withdraw(lead, stored)
        self.refused(
            "UPDATE nonconformance_recordfile SET withdrawal_reason = %s WHERE id = %s",
            ["Another reason", withdrawn.pk],
        )
        self.refused(
            "UPDATE nonconformance_recordfile SET withdrawn_at = NULL, withdrawn_by_id = NULL, "
            "withdrawal_reason = '' WHERE id = %s",
            [withdrawn.pk],
        )
        [current] = add(agent, owned)
        with pytest.raises(DatabaseError), transaction.atomic():
            RecordFile.objects.filter(pk=current.pk).update(withdrawal_reason="No date")


# ------------------------------------------------------------------------------ pages


def upload(name="fridge-log.txt", data=LOG):
    return SimpleUploadedFile(name, data, content_type="text/plain")


class TestRecordPage:
    def test_files_are_listed_with_a_download_link(self, client, owned, agent, tech):
        [stored] = add(agent, owned, description="Printer test page")
        client.force_login(tech)
        page = main(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        download = reverse("nonconformance:file-download", args=[owned.pk, stored.pk])
        assert 'id="files-heading"' in page
        assert f'href="{download}"' in page
        assert "fridge-log.txt" in page and "Printer test page" in page
        assert "Not scanned" in page
        assert reverse("nonconformance:files-add", args=[owned.pk]) not in page
        withdraw_url = reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk])
        assert withdraw_url not in page

    def test_the_owner_sees_add_files_and_a_supervisor_also_withdraw(
        self, client, owned, agent, lead
    ):
        [stored] = add(agent, owned)
        withdraw_url = reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk])
        client.force_login(agent)
        page = main(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        assert reverse("nonconformance:files-add", args=[owned.pk]) in page
        assert withdraw_url not in page
        client.force_login(lead)
        page = main(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        assert reverse("nonconformance:files-add", args=[owned.pk]) in page
        assert withdraw_url in page

    def test_a_withdrawn_file_links_for_a_supervisor_only(self, client, owned, agent, lead):
        [stored] = add(agent, owned)
        withdraw(lead, stored, reason="Shows the wrong printer.")
        download = reverse("nonconformance:file-download", args=[owned.pk, stored.pk])
        withdraw_url = reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk])
        client.force_login(agent)
        page = main(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        assert "fridge-log.txt" in page and "Withdrawn" in page
        assert "Shows the wrong printer." in page
        assert f'href="{download}"' not in page
        client.force_login(lead)
        page = main(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        assert f'href="{download}"' in page
        assert withdraw_url not in page

    def test_a_closed_record_offers_no_add_files(self, client, owned, agent, lead, lead2):
        close_record(owned, agent, lead2)
        client.force_login(lead)
        page = main(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        assert reverse("nonconformance:files-add", args=[owned.pk]) not in page
        assert "No files yet" in page

    def test_the_history_names_the_file_and_the_reason(self, client, owned, agent, lead):
        [stored] = add(agent, owned)
        withdraw(lead, stored, reason="Shows the wrong printer.")
        client.force_login(agent)
        page = main(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        history = page[page.index('id="history-heading"') :]
        assert "File added" in history and "File withdrawn" in history
        assert history.count("fridge-log.txt") >= 2
        assert "Shows the wrong printer." in history

    def test_the_contents_list_counts_the_files(self, client, owned, agent):
        add(agent, owned, files=[log_file("a.txt"), log_file("b.txt")])
        client.force_login(agent)
        page = text(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        assert "Files (2)" in page


class TestAddFilesPage:
    def url(self, nc):
        return reverse("nonconformance:files-add", args=[nc.pk])

    def test_the_owner_adds_files_and_returns_to_the_record(self, client, owned, agent):
        client.force_login(agent)
        page = text(client.get(self.url(owned)))
        assert 'enctype="multipart/form-data"' in page
        assert "names a patient" in page
        response = client.post(
            self.url(owned),
            {
                "reason": "Preserve the supporting evidence.",
                "expected_revision": owned.revision,
                "description": "Printer test page",
                "files": [upload("a.txt"), upload("b.txt")],
            },
            follow=True,
        )
        assert response.redirect_chain[-1][0] == reverse("nonconformance:detail", args=[owned.pk])
        assert "Saved to the record&#x27;s files." in text(response)
        assert RecordFile.objects.filter(nonconformance=owned).count() == 2

    def test_a_stale_form_is_refused_with_the_description_kept(self, client, owned, agent, lead):
        client.force_login(agent)
        drawn = fresh(owned)
        services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=lead,
            nc=drawn,
            expected_revision=drawn.revision,
            status=Status.INVESTIGATING,
        )
        response = client.post(
            self.url(owned),
            {
                "reason": "Preserve the supporting evidence.",
                "expected_revision": drawn.revision,
                "description": "Printer test page",
                "files": [upload()],
            },
        )
        assert response.status_code == 200
        assert services.STALE in response.context["form"].non_field_errors()
        assert services.STALE in main(response)
        assert "Printer test page" in main(response)
        assert not RecordFile.objects.exists()

    def test_a_refused_file_type_is_named_and_nothing_stored(self, client, owned, agent):
        client.force_login(agent)
        response = client.post(
            self.url(owned),
            {
                "reason": "Preserve the supporting evidence.",
                "expected_revision": owned.revision,
                "description": "Script",
                "files": [SimpleUploadedFile("run.exe", b"MZ\x00\x00")],
            },
        )
        assert response.status_code == 200
        assert "this type of file is not accepted" in text(response)
        assert not RecordFile.objects.exists()
        assert fresh(owned).revision == owned.revision

    def test_staff_who_do_not_work_it_are_refused(self, client, owned, tech):
        client.force_login(tech)
        assert client.get(self.url(owned)).status_code == 403
        response = client.post(
            self.url(owned),
            {
                "reason": "Preserve the supporting evidence.",
                "expected_revision": owned.revision,
                "description": "x",
                "files": [upload()],
            },
        )
        assert response.status_code == 403
        assert not RecordFile.objects.exists()

    @pytest.mark.parametrize("who", ["no_role", "portal"])
    def test_accounts_without_a_staff_role_are_refused(self, client, owned, who, request):
        client.force_login(request.getfixturevalue(who))
        response = client.post(
            self.url(owned),
            {
                "reason": "Preserve the supporting evidence.",
                "expected_revision": owned.revision,
                "description": "x",
                "files": [upload()],
            },
        )
        assert response.status_code in (403, 404)
        assert not RecordFile.objects.exists()

    def test_a_closed_record_returns_to_the_record_with_the_reason(
        self, client, owned, agent, lead, lead2
    ):
        close_record(owned, agent, lead2)
        client.force_login(lead)
        response = client.get(self.url(owned), follow=True)
        assert response.redirect_chain[-1][0] == reverse("nonconformance:detail", args=[owned.pk])
        assert services.CLOSED in text(response)


class TestWithdrawPage:
    def test_a_supervisor_withdraws_from_the_form(self, client, owned, agent, lead):
        [stored] = add(agent, owned)
        url = reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk])
        client.force_login(lead)
        page = text(client.get(url))
        assert "fridge-log.txt" in page
        current = fresh(owned)
        response = client.post(
            url, {"expected_revision": current.revision, "reason": "Wrong log."}, follow=True
        )
        assert "File withdrawn." in text(response)
        assert fresh(stored).withdrawal_reason == "Wrong log."

    def test_staff_who_are_no_supervisor_are_refused(self, client, owned, agent):
        [stored] = add(agent, owned)
        url = reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk])
        client.force_login(agent)
        assert client.get(url).status_code == 403
        current = fresh(owned)
        response = client.post(url, {"expected_revision": current.revision, "reason": "x"})
        assert response.status_code == 403
        assert fresh(stored).withdrawn_at is None

    def test_a_file_under_another_record_number_is_not_found(
        self, client, owned, other, agent, lead
    ):
        [stored] = add(agent, owned)
        client.force_login(lead)
        url = reverse("nonconformance:file-withdraw", args=[other.pk, stored.pk])
        assert client.get(url).status_code == 404
        response = client.post(url, {"expected_revision": other.revision, "reason": "x"})
        assert response.status_code == 404
        assert fresh(stored).withdrawn_at is None

    def test_a_withdrawn_file_returns_to_the_record(self, client, owned, agent, lead):
        [stored] = add(agent, owned)
        withdraw(lead, stored)
        client.force_login(lead)
        url = reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk])
        response = client.get(url, follow=True)
        assert response.redirect_chain[-1][0] == reverse("nonconformance:detail", args=[owned.pk])
        assert "This file was already withdrawn." in text(response)

    def test_a_form_drawn_before_a_change_is_stale_with_the_reason_kept(
        self, client, owned, agent, lead
    ):
        [stored] = add(agent, owned)
        drawn = fresh(owned)
        services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=agent,
            nc=drawn,
            expected_revision=drawn.revision,
            status=Status.INVESTIGATING,
        )
        client.force_login(lead)
        response = client.post(
            reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk]),
            {"expected_revision": drawn.revision, "reason": "Wrong log, typed earlier."},
        )
        assert response.status_code == 200
        assert services.STALE in response.context["form"].non_field_errors()
        assert services.STALE in main(response)
        assert "Wrong log, typed earlier." in main(response)
        assert fresh(stored).withdrawn_at is None


class TestDownload:
    def url(self, nc, record_file):
        return reverse("nonconformance:file-download", args=[nc.pk, record_file.pk])

    @pytest.mark.parametrize("who", ["tech", "agent", "lead", "admin", "account_manager"])
    def test_every_staff_role_downloads_with_a_generated_name(
        self, client, owned, agent, who, request, make_user
    ):
        [stored] = add(agent, owned)
        reader = (
            make_user("manager", "account_manager")
            if who == "account_manager"
            else request.getfixturevalue(who)
        )
        client.force_login(reader)
        response = client.get(self.url(owned, stored))
        assert response.status_code == 200
        assert response.content == LOG
        number = fresh(owned).number
        assert response["Content-Disposition"] == (
            f'attachment; filename="{number}-file-{stored.pk}.txt"'
        )
        assert "fridge-log" not in response["Content-Disposition"]
        assert response["X-Content-Type-Options"] == "nosniff"
        assert response["Content-Security-Policy"] == "default-src 'none'; sandbox"
        assert "no-store" in response["Cache-Control"]
        assert response["Content-Length"] == str(len(LOG))

    def test_only_clean_files_download_even_after_withdrawal(
        self, client, owned, agent, lead, settings
    ):
        settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
        clean, held = add(agent, owned, files=[log_file(), log_file("other.txt", b"other")])
        detail = reverse("nonconformance:detail", args=[owned.pk])
        client.force_login(lead)
        page = main(client.get(detail))
        assert "Awaiting scan" in page
        for file in clean, held:
            assert f'href="{self.url(owned, file)}"' not in page
            assert client.get(self.url(owned, file)).status_code == 403
        assert not FileDownload.objects.exists()

        requests = ScanRequest.objects.filter(source=RecordFile._meta.label_lower)
        scanning.complete(requests.get(object_id=clean.pk))
        scanning.complete(requests.get(object_id=held.pk), reason="detected")
        settings.ATTACHMENT_SCANNER_SOCKET = ""
        withdraw(lead, held)
        page = main(client.get(detail))
        assert "Scanned (clean)" in page and f'href="{self.url(owned, clean)}"' in page
        assert "Quarantined" in page and "The scanner detected a threat." in page
        assert "other.txt" in page and f'href="{self.url(owned, held)}"' not in page
        assert client.get(self.url(owned, held)).status_code == 403
        assert client.get(self.url(owned, clean)).content == LOG
        assert FileDownload.objects.get().file_id == clean.pk
        history = reverse("nonconformance:file-downloads", args=[owned.pk])
        assert "Scanned (clean)" in main(client.get(history))

    def test_a_withdrawn_file_downloads_for_a_supervisor_only(self, client, owned, agent, lead):
        [stored] = add(agent, owned)
        withdraw(lead, stored)
        client.force_login(agent)
        assert client.get(self.url(owned, stored)).status_code == 403
        client.force_login(lead)
        assert client.get(self.url(owned, stored)).status_code == 200

    def test_a_file_under_another_record_number_is_not_found(self, client, owned, other, agent):
        [stored] = add(agent, owned)
        client.force_login(agent)
        assert client.get(self.url(other, stored)).status_code == 404
        assert (
            client.get(
                reverse("nonconformance:file-download", args=[owned.pk, stored.pk + 999])
            ).status_code
            == 404
        )

    @pytest.mark.parametrize("who", ["no_role", "portal"])
    def test_accounts_without_a_staff_role_get_nothing(self, client, owned, agent, who, request):
        [stored] = add(agent, owned)
        client.force_login(request.getfixturevalue(who))
        response = client.get(self.url(owned, stored))
        assert response.status_code in (403, 404)
        assert LOG not in response.content

    def test_signed_out_visitors_go_to_sign_in(self, client, owned, agent):
        [stored] = add(agent, owned)
        response = client.get(self.url(owned, stored))
        assert response.status_code == 302
        assert LOG not in response.content

    def test_the_module_switched_off_answers_404(self, client, owned, agent, lead):
        [stored] = add(agent, owned)
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
        client.force_login(lead)
        for url in (
            self.url(owned, stored),
            reverse("nonconformance:files-add", args=[owned.pk]),
            reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk]),
        ):
            assert client.get(url).status_code == 404, url

    def test_only_get(self, client, owned, agent):
        [stored] = add(agent, owned)
        client.force_login(agent)
        assert client.post(self.url(owned, stored)).status_code == 405


# ------------------------------------------------------------------------------ download records


class TestDownloadRecords:
    def url(self, nc, record_file):
        return reverse("nonconformance:file-download", args=[nc.pk, record_file.pk])

    def test_each_download_is_recorded_with_who_which_file_and_the_request(
        self, client, owned, agent, tech
    ):
        [stored] = add(agent, owned)
        client.force_login(tech)
        response = client.get(self.url(owned, stored))
        assert response.status_code == 200
        again = client.get(self.url(owned, stored))
        rows = list(FileDownload.objects.order_by("id"))
        assert len(rows) == 2
        assert [row.request_ref for row in rows] == [
            response["X-Request-ID"],
            again["X-Request-ID"],
        ]
        assert {row.account_id for row in rows} == {tech.pk}
        assert {row.file_id for row in rows} == {stored.pk}
        assert {row.nonconformance_id for row in rows} == {owned.pk}
        assert all(row.request_ref for row in rows)
        assert all(row.occurred_at is not None for row in rows)

    def test_a_refused_or_missing_download_leaves_no_record(
        self, client, owned, other, agent, lead
    ):
        [stored] = add(agent, owned)
        withdraw(lead, stored)
        client.force_login(agent)
        assert client.get(self.url(owned, stored)).status_code == 403
        assert client.get(self.url(other, stored)).status_code == 404
        assert not FileDownload.objects.exists()

    def test_a_download_whose_record_cannot_be_written_is_not_sent(
        self, client, owned, agent, monkeypatch
    ):
        [stored] = add(agent, owned)
        client.force_login(agent)

        def refuse(*args, **kwargs):
            raise DatabaseError("no room")

        monkeypatch.setattr(FileDownload.objects, "bulk_create", refuse)
        client.raise_request_exception = False
        response = client.get(self.url(owned, stored))
        assert response.status_code == 500
        assert LOG not in response.content

    def test_the_database_refuses_to_change_or_delete_a_record(self, client, owned, agent):
        [stored] = add(agent, owned)
        client.force_login(agent)
        client.get(self.url(owned, stored))
        row = FileDownload.objects.get()
        for statement in (
            "UPDATE nonconformance_filedownload SET account_id = account_id + 1 WHERE id = %s",
            "DELETE FROM nonconformance_filedownload WHERE id = %s",
        ):
            with pytest.raises(DatabaseError), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(statement, [row.pk])


class TestWhoDownloaded:
    def url(self, nc, **query):
        base = reverse("nonconformance:file-downloads", args=[nc.pk])
        return base + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")

    def download(self, client, nc, record_file):
        return client.get(reverse("nonconformance:file-download", args=[nc.pk, record_file.pk]))

    def test_a_supervisor_reads_who_downloaded_newest_first(self, client, owned, agent, tech, lead):
        [first, second] = add(agent, owned, files=[log_file("a.txt"), log_file("b.txt")])
        client.force_login(tech)
        self.download(client, owned, first)
        client.force_login(agent)
        self.download(client, owned, second)
        client.force_login(lead)
        page = main(client.get(self.url(owned)))
        assert page.index("b.txt") < page.index("a.txt")
        assert "tech" in page and "agent" in page
        refs = list(FileDownload.objects.values_list("request_ref", flat=True))
        assert all(ref in page for ref in refs)
        detail = main(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        assert reverse("nonconformance:file-downloads", args=[owned.pk]) in detail

    @pytest.mark.parametrize("who", ["agent", "tech"])
    def test_staff_who_are_no_supervisor_are_refused(self, client, owned, agent, who, request):
        [stored] = add(agent, owned)
        client.force_login(agent)
        self.download(client, owned, stored)
        client.force_login(request.getfixturevalue(who))
        assert client.get(self.url(owned)).status_code == 403
        detail = main(client.get(reverse("nonconformance:detail", args=[owned.pk])))
        assert reverse("nonconformance:file-downloads", args=[owned.pk]) not in detail

    @pytest.mark.parametrize("who", ["no_role", "portal"])
    def test_accounts_without_a_staff_role_are_refused(self, client, owned, who, request):
        client.force_login(request.getfixturevalue(who))
        assert client.get(self.url(owned)).status_code in (403, 404)

    def test_the_module_switched_off_answers_404(self, client, owned, lead):
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
        client.force_login(lead)
        assert client.get(self.url(owned)).status_code == 404

    def test_an_unknown_record_is_not_found(self, client, owned, lead):
        client.force_login(lead)
        assert (
            client.get(reverse("nonconformance:file-downloads", args=[owned.pk + 999])).status_code
            == 404
        )

    def test_no_downloads_yet(self, client, owned, lead):
        client.force_login(lead)
        assert "No downloads yet" in main(client.get(self.url(owned)))

    def test_pages_are_drawn_as_of_the_first(self, client, owned, agent, lead, settings):
        [stored] = add(agent, owned)
        client.force_login(agent)
        for _ in range(26):
            self.download(client, owned, stored)
        client.force_login(lead)
        first = main(client.get(self.url(owned)))
        newest = FileDownload.objects.order_by("-id").first()
        assert f"upto={newest.pk}" in first
        oldest = FileDownload.objects.order_by("id").first()
        # Downloads recorded after the first page was drawn do not move a row to the next.
        client.force_login(agent)
        self.download(client, owned, stored)
        client.force_login(lead)
        second = main(client.get(self.url(owned, page=2, upto=newest.pk)))
        assert oldest.request_ref in second
        assert second.count('class="vr-request-id"') == 1
        # An upto beyond the newest is held to the newest now.
        latest = FileDownload.objects.order_by("-id").first()
        capped = main(client.get(self.url(owned, upto=latest.pk + 1000)))
        assert latest.request_ref in capped
