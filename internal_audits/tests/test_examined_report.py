"""What an internal audit examined, fixed by its report: the facts a report and an acknowledgement
sign, the checksum of what the signing page shows, and the rules the database keeps (no delete, a
removal once and not after the report, no new row after it, a document's own version, the reversal
of migration 0002). Synthetic data only."""

import json

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from django.utils.html import escape

from core.models import SignOff
from internal_audits import services
from internal_audits.models import AuditFile, AuditStatus, ExaminedRecord
from internal_audits.tests.conftest import PASSWORD, fresh, go, prepare_and_sign
from internal_audits.tests.test_examined import NOTE, add, record_args, refused
from internal_audits.tests.test_examined_files import add as add_file
from internal_audits.tests.test_examined_files import log_file
from internal_audits.tests.test_pages import form_inputs, main, url
from links import services as link_services
from nonconformance.signing import SIGNED_CHANGED, facts_digest

pytestmark = pytest.mark.django_db


@pytest.fixture
def full(running, aud, sup, make_ticket, make_document, lis):
    """In progress with a ticket, a nonconformance, a document, a record in another system and a
    file listed."""
    from nonconformance import services as nc_services

    nc = nc_services.raise_nonconformance(
        actor=sup, title="Jam", description="Two jams.", source="equipment", severity="minor"
    )
    ticket = make_ticket()
    document = make_document()
    add(aud, running, "ticket", ticket.number)
    add(aud, running, "quality", nc.number)
    add(aud, running, "document", document.number)
    go(
        services.link_examined_record,
        aud,
        running,
        **record_args(lis),
        reason="Cite the external evidence.",
    )
    add_file(aud, running)
    return running


def content_of(audit):
    return json.loads(SignOff.objects.get(pk=fresh(audit).report_sign_off_id).content)


# --- 8. the report signs it ---------------------------------------------------------------------


class TestReportSigns:
    def test_the_facts_list_each_kind_and_the_files(self, full, sup):
        facts = services.report_facts(full, sup)
        assert [item["kind"] for item in facts["examined"]] == [
            "Ticket",
            "Nonconformance",
            "Controlled document",
            "Record in another system",
        ]
        document = facts["examined"][2]
        assert document["version"] == "3" and document["number"] == "SOP-TEST-001"
        record = facts["examined"][3]["record"]
        assert record["identifier"] == "ORD-TEST-000101"
        assert record["label"] == "Order ORD-TEST-000101"
        assert record["record_type"] == "Order" and record["system"]
        assert facts["examined"][0]["note"] == NOTE
        (audit_file,) = facts["files"]
        assert audit_file["sha256"] and audit_file["withdrawn"] is False

    def test_removed_rows_are_not_in_the_facts(self, full, aud):
        row = ExaminedRecord.objects.filter(audit=full, kind="nonconformance").get()
        go(services.remove_examined, aud, full, examined=row, reason="Listed by mistake.")
        kinds = [item["kind"] for item in services.report_facts(full, aud)["examined"]]
        assert "Nonconformance" not in kinds and len(kinds) == 3

    def test_signing_fixes_the_examined_records_and_files_in_the_sign_off(self, full, sup):
        ticket = ExaminedRecord.objects.get(audit=full, kind="ticket").request
        prepare_and_sign(sup, full, summary="Receiving is in order.")
        signed = SignOff.objects.get(pk=fresh(full).report_sign_off_id)
        for expected in (ticket.number, "SOP-TEST-001", "ORD-TEST-000101", NOTE, "balance-log"):
            assert expected in signed.content, expected
        assert fresh(full).status == AuditStatus.REPORTED
        assert json.loads(signed.content)  # the record's facts, as JSON

    def test_the_signer_is_the_reader_of_the_tickets_signed(
        self, make_audit, aud2, sup, make_ticket, allow_lead_signature
    ):
        secret = make_ticket(restricted=True, subject="Restricted subject")
        ordinary = make_ticket(subject="Ordinary subject")
        audit = make_audit(lead=aud2, auditors=[sup])
        for who in (aud2, sup):
            go(
                services.state_independence,
                who,
                audit,
                reason="The work selected is outside my responsibilities.",
            )
        audit = go(services.start, aud2, audit, reason="The audit team is ready to begin.")
        add(sup, audit, "ticket", secret.number)
        add(sup, audit, "ticket", ordinary.number)
        prepare_and_sign(aud2, audit, summary="Done.", signer=aud2)
        signed = SignOff.objects.get(pk=fresh(audit).report_sign_off_id).content
        assert ordinary.number in signed and secret.number not in signed

    @pytest.mark.parametrize("change", ["add", "remove", "file", "label", "withdraw"])
    def test_a_change_after_the_page_was_drawn_is_refused_at_signing(
        self, full, aud, sup, make_ticket, change
    ):
        digest = facts_digest(services.report_facts(full, sup), sup)
        if change == "add":
            add(aud, full, "ticket", make_ticket(subject="Second").number)
        elif change == "remove":
            row = ExaminedRecord.objects.filter(audit=full, kind="ticket").get()
            go(services.remove_examined, aud, full, examined=row, reason="Wrong one.")
        elif change == "file":
            add_file(aud, full, files=[log_file("second.txt", b"other\n")])
        elif change == "label":
            link = ExaminedRecord.objects.get(audit=full, kind="record").link
            link_services.update_link(
                actor=sup,
                link_id=link.pk,
                expected_revision=link.revision,
                display_label="Renamed order",
                reason="Typo.",
            )
        else:
            audit_file = AuditFile.objects.get(audit=full)
            go(services.withdraw_file, sup, full, audit_file=audit_file, reason="Wrong file.")
        error = refused(
            Exception,
            services.prepare_report,
            actor=sup,
            reason="Report the inspection.",
            audit=full,
            expected_revision=fresh(full).revision,
            summary="Done.",
            shown_digest=digest,
        )
        assert SIGNED_CHANGED in getattr(error, "messages", [str(error)])
        assert fresh(full).status == AuditStatus.IN_PROGRESS
        assert not SignOff.objects.filter(record_type="internal_audits.audit").exists()

    def test_the_digest_of_unchanged_facts_signs(self, full, sup, sup2):
        prepared = go(
            services.prepare_report,
            sup,
            full,
            summary="Done.",
            reason="The team has completed its review.",
        )
        digest = facts_digest(services.prepared_facts(prepared, sup2), sup2)
        go(
            services.sign_report,
            sup2,
            prepared,
            shown_digest=digest,
            reason="The findings support the report.",
        )
        assert fresh(full).status == AuditStatus.REPORTED

    def test_a_label_edit_of_an_examined_link_changes_the_facts(self, full, sup):
        link = ExaminedRecord.objects.get(audit=full, kind="record").link
        before = services.report_facts(full, sup)
        link_services.update_link(
            actor=sup,
            link_id=link.pk,
            expected_revision=link.revision,
            display_label="Renamed order",
            reason="Typo.",
        )
        after = services.report_facts(full, sup)
        assert after["examined"][3]["record"]["label"] == "Renamed order"
        assert facts_digest(before, sup) != facts_digest(after, sup)

    def test_the_signing_page_is_refused_when_what_was_examined_changed(
        self, client, full, aud, sup, sup2, make_ticket
    ):
        go(
            services.prepare_report,
            sup,
            full,
            summary="In order.",
            reason="The team has completed its review.",
        )
        client.force_login(sup2)
        address = url("report", full.pk)
        drawn = form_inputs(client.get(address))
        add(aud, full, "ticket", make_ticket(subject="Second").number)
        go(services.prepare_report, sup, full, summary="In order.", reason="New ticket.")
        drawn["expected_revision"] = fresh(full).revision  # only the checksum differs
        refused_page = client.post(
            address, {**drawn, "confirm_username": sup2.username, "confirm_password": PASSWORD}
        )
        assert refused_page.status_code == 200
        assert escape(SIGNED_CHANGED) in main(refused_page)
        assert fresh(full).status == AuditStatus.IN_PROGRESS
        # Drawn again with what is examined now: that checksum signs.
        again = form_inputs(refused_page)
        assert again["shown_digest"] != drawn["shown_digest"]
        signed = client.post(
            address, {**again, "confirm_username": sup2.username, "confirm_password": PASSWORD}
        )
        assert signed.status_code == 302
        assert fresh(full).status == AuditStatus.REPORTED

    def test_the_page_lists_what_the_report_signs(self, client, full, sup, sup2, settings):
        settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
        go(
            services.prepare_report,
            sup,
            full,
            summary="In order.",
            reason="The team has completed its review.",
        )
        client.force_login(sup2)
        page = main(client.get(url("report", full.pk)))
        assert "What was examined" in page and "ORD-TEST-000101" in page
        assert "SOP-TEST-001" in page and "balance-log-SECRETNAME.txt" in page
        assert "Files" in page
        assert "Current scan (outside the signature) · Awaiting scan" in page


# --- 8. the acknowledgement ---------------------------------------------------------------------


class TestAcknowledgement:
    def test_its_facts_include_what_was_examined_and_the_files(self, full, sup, manager):
        audit = prepare_and_sign(sup, full, summary="Done.")
        report = services.report_sign_off(audit)
        facts = services.acknowledgement_facts(audit, report, manager)
        assert [item["kind"] for item in facts["examined"]][-1] == "Record in another system"
        assert len(facts["examined"]) == 4
        assert len(facts["files"]) == 1
        assert facts["report"]["sign_off_id"] == report.pk

    def test_a_ticket_is_listed_only_for_a_reader_who_may_open_it(
        self, make_audit, aud2, sup, manager, make_ticket
    ):
        secret = make_ticket(restricted=True, subject="Restricted subject")
        audit = make_audit(lead=sup, auditors=[aud2])
        for who in (sup, aud2):
            go(
                services.state_independence,
                who,
                audit,
                reason="The work selected is outside my responsibilities.",
            )
        audit = go(services.start, sup, audit, reason="The audit team is ready to begin.")
        add(sup, audit, "ticket", secret.number)
        audit = prepare_and_sign(sup, audit, summary="Done.")
        report = services.report_sign_off(audit)
        assert services.acknowledgement_facts(audit, report, sup)["examined"]
        assert services.acknowledgement_facts(audit, report, manager)["examined"] == []

    def test_a_withdrawal_after_the_report_changes_what_is_acknowledged(
        self, client, full, sup, manager
    ):
        audit = prepare_and_sign(sup, full, summary="Done.")
        report = services.report_sign_off(audit)
        digest = facts_digest(services.acknowledgement_facts(audit, report, manager), manager)
        (audit_file,) = AuditFile.objects.filter(audit=audit)
        go(services.withdraw_file, sup, audit, audit_file=audit_file, reason="Names a patient.")
        error = refused(
            Exception,
            services.acknowledge,
            actor=manager,
            audit=audit,
            expected_revision=fresh(audit).revision,
            shown_digest=digest,
        )
        assert SIGNED_CHANGED in getattr(error, "messages", [str(error)])
        assert fresh(audit).acknowledged_at is None

    def test_the_page_lists_what_was_examined(self, client, full, sup, manager):
        prepare_and_sign(sup, full, summary="Done.")
        client.force_login(manager)
        response = client.get(url("acknowledge", full.pk))
        assert response.status_code == 200
        assert "What was examined" in main(response) and "ORD-TEST-000101" in main(response)
        acknowledged = client.post(
            url("acknowledge", full.pk),
            {
                **form_inputs(response),
                "confirm_username": manager.username,
                "confirm_password": PASSWORD,
            },
        )
        assert acknowledged.status_code == 302

    def test_a_reported_audit_refuses_adding_and_removing(self, full, sup, aud, make_ticket):
        prepare_and_sign(sup, full, summary="Done.")
        row = ExaminedRecord.objects.filter(audit=full).first()
        assert refused(Exception, add, aud, full, "ticket", make_ticket(subject="Late").number)
        assert refused(
            Exception, go, services.remove_examined, aud, full, examined=row, reason="Late."
        )
        assert fresh(row).removed_at is None


# --- 7. what the database keeps -----------------------------------------------------------------


def raw_row(audit, user, **fields):
    return ExaminedRecord.objects.create(audit=audit, added_by=user, **fields)


class TestExaminedTriggers:
    @pytest.fixture
    def listed(self, running, aud, make_ticket):
        return add(aud, running, "ticket", make_ticket().number)

    def test_a_row_cannot_be_deleted(self, listed):
        with pytest.raises(DatabaseError, match="cannot be deleted"), transaction.atomic():
            ExaminedRecord.objects.filter(pk=listed.pk)._raw_delete(using="default")
        assert ExaminedRecord.objects.filter(pk=listed.pk).exists()

    def test_a_removed_row_cannot_be_deleted_either(self, running, aud, listed):
        go(services.remove_examined, aud, running, examined=listed, reason="Wrong one.")
        with pytest.raises(DatabaseError, match="cannot be deleted"), transaction.atomic():
            ExaminedRecord.objects.filter(pk=listed.pk)._raw_delete(using="default")

    @pytest.mark.parametrize("column", ["note", "kind", "added_at"])
    def test_other_columns_cannot_be_updated(self, listed, sup, column):
        values = {"note": "Changed", "kind": "capa", "added_at": timezone.now()}
        with pytest.raises(DatabaseError), transaction.atomic():
            ExaminedRecord.objects.filter(pk=listed.pk).update(
                removed_at=timezone.now(),
                removed_by=sup,
                removal_reason="Why.",
                **{column: values[column]},
            )
        assert fresh(listed).note == NOTE

    def test_a_note_cannot_change_without_a_removal(self, listed):
        with pytest.raises(DatabaseError, match="only be removed once"), transaction.atomic():
            ExaminedRecord.objects.filter(pk=listed.pk).update(note="Changed")

    def test_a_row_is_removed_once_only(self, running, aud, sup, listed):
        go(services.remove_examined, aud, running, examined=listed, reason="First.")
        with pytest.raises(DatabaseError, match="only be removed once"), transaction.atomic():
            ExaminedRecord.objects.filter(pk=listed.pk).update(
                removed_at=timezone.now(), removed_by=sup, removal_reason="Second."
            )
        assert fresh(listed).removal_reason == "First."

    def test_no_removal_after_the_report_even_by_raw_update(self, running, aud, sup, listed):
        prepare_and_sign(sup, running, summary="Done.")
        with pytest.raises(DatabaseError, match="no longer change"), transaction.atomic():
            ExaminedRecord.objects.filter(pk=listed.pk).update(
                removed_at=timezone.now(), removed_by=sup, removal_reason="Late."
            )
        assert fresh(listed).removed_at is None

    def test_a_reported_audit_takes_no_new_row_by_raw_insert(
        self, reported_audit, sup, make_ticket
    ):
        with pytest.raises(DatabaseError, match="takes no new record"), transaction.atomic():
            raw_row(reported_audit, sup, kind="ticket", request=make_ticket())

    def test_a_closed_audit_takes_no_new_row_by_raw_insert(self, closed_audit, sup, make_ticket):
        with pytest.raises(DatabaseError, match="takes no new record"), transaction.atomic():
            raw_row(closed_audit, sup, kind="ticket", request=make_ticket())

    def test_a_version_of_another_document_is_refused(self, running, aud, make_document):
        first = make_document("SOP-TEST-001")
        second = make_document("SOP-TEST-002")
        version_of_second = second.versions.get()
        with pytest.raises(DatabaseError, match="version of the document"), transaction.atomic():
            raw_row(running, aud, kind="document", document=first, version=version_of_second)
        # Its own version, and none, are accepted.
        raw_row(running, aud, kind="document", document=first, version=first.versions.get())
        raw_row(running, aud, kind="document", document=second)

    def test_the_check_constraint_wants_exactly_one_target(self, running, aud, make_ticket, nc_row):
        ticket = make_ticket()
        with pytest.raises(DatabaseError), transaction.atomic():
            raw_row(running, aud, kind="ticket", request=ticket, nonconformance=nc_row)
        with pytest.raises(DatabaseError), transaction.atomic():
            raw_row(running, aud, kind="ticket")
        with pytest.raises(DatabaseError), transaction.atomic():
            raw_row(running, aud, kind="capa", request=ticket)

    def test_a_live_duplicate_is_refused_by_the_database(self, running, aud, listed):
        with pytest.raises(DatabaseError), transaction.atomic():
            raw_row(running, aud, kind="ticket", request=listed.request)


@pytest.fixture
def nc_row(sup):
    from nonconformance import services as nc_services

    return nc_services.raise_nonconformance(
        actor=sup, title="Jam", description="Two jams.", source="equipment", severity="minor"
    )


# --- 7. migration 0002 reversal -----------------------------------------------------------------

BEFORE = [("internal_audits", "0001_initial")]


@pytest.mark.django_db(transaction=True)
def test_the_reversal_is_refused_while_a_record_examined_exists(running, aud, make_ticket):
    add(aud, running, "ticket", make_ticket().number)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="cannot be reversed"):
            MigrationExecutor(connection).migrate(BEFORE)
        applied = MigrationExecutor(connection).recorder.applied_migrations()
        assert ("internal_audits", "0002_examined") in applied
        assert ExaminedRecord.objects.count() == 1
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db(transaction=True)
def test_the_reversal_is_refused_while_only_a_file_exists(running, aud):
    add_file(aud, running)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="cannot be reversed"):
            MigrationExecutor(connection).migrate(BEFORE)
        assert AuditFile.objects.count() == 1
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db(transaction=True)
def test_the_reversal_and_reapplication_work_while_nothing_was_examined(running):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(BEFORE)
        assert "internal_audits_examinedrecord" not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert "internal_audits_examinedrecord" in connection.introspection.table_names()
    assert not ExaminedRecord.objects.exists()
