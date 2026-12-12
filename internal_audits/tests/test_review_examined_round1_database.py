"""PostgreSQL history, rollback and upgrade of synthetic internal audit evidence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from core import signoffs
from core.models import SignOff
from internal_audits import services
from internal_audits.models import AuditFile, AuditFileBlob, AuditFileDownload, ExaminedRecord
from internal_audits.tests.conftest import PASSWORD, fresh, go
from internal_audits.tests.previous_release import pre_laboratory_worker
from internal_audits.tests.test_examined import add, record_args
from internal_audits.tests.test_examined_files import LOG
from internal_audits.tests.test_examined_files import add as add_file
from internal_audits.tests.test_pages import form_inputs, url
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db
BEFORE = [("internal_audits", "0001_initial")]
EXAMINED_TABLES = {
    model._meta.db_table for model in (ExaminedRecord, AuditFile, AuditFileBlob, AuditFileDownload)
}


def downgrade():
    MigrationExecutor(connection).migrate(BEFORE)


@pytest.mark.django_db(transaction=True)
def test_manager_can_acknowledge_a_report_signed_before_the_examined_tables(
    running, sup, manager, monkeypatch, client
):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    summary = "Synthetic pre-upgrade report."
    try:
        downgrade()
        assert EXAMINED_TABLES.isdisjoint(connection.introspection.table_names())
        # The 0001 service signed these same report facts without the two new sections
        # and without looking for external links on the audit.
        with pre_laboratory_worker(), monkeypatch.context() as old:
            old.setattr(services, "examined_facts", lambda audit, reader: {})
            old.setattr(services, "examined_link_ids", lambda audit: [])
            from internal_audits.tests import previous_release

            reported = previous_release.sign_report(
                audit=running, actor=sup, expected_revision=running.revision, summary=summary
            )
        report = SignOff.objects.get(pk=reported.report_sign_off_id)
        old_content = report.content
        assert "examined" not in signoffs.signed(report)["record"]
        assert "files" not in signoffs.signed(report)["record"]
    finally:
        MigrationExecutor(connection).migrate(latest)

    assert EXAMINED_TABLES <= set(connection.introspection.table_names())
    client.force_login(manager)
    detail = client.get(url("detail", running.pk))
    assert detail.status_code == 200
    assert detail.context["report_sign_off"].is_intact
    assert summary in detail.content.decode()
    address = url("acknowledge", running.pk)
    page = client.get(address)
    assert page.status_code == 200
    response = client.post(
        address,
        {**form_inputs(page), "confirm_username": manager.username, "confirm_password": PASSWORD},
    )
    assert response.status_code == 302
    closed = fresh(running)
    assert closed.status == "closed"
    acknowledgement = SignOff.objects.get(pk=closed.acknowledgement_sign_off_id)
    assert signoffs.intact(acknowledgement)
    acknowledged = signoffs.signed(acknowledgement)["record"]
    assert acknowledged["examined"] == acknowledged["files"] == []
    assert acknowledged["report"]["checksum"] == report.checksum
    assert fresh(report).content == old_content
    assert signoffs.intact(fresh(report))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("evidence", ["external-record", "file"])
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_downgrade_uses_the_outcome_of_the_first_evidence_transaction(
    running, aud, lis, evidence, commit
):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                if evidence == "external-record":
                    row = go(
                        services.link_examined_record,
                        aud,
                        running,
                        **record_args(lis),
                        reason="Cite the external evidence.",
                    )
                else:
                    (row,) = add_file(aud, running)
                pid, reversal = submit(pool, downgrade)
                assert wait_until_finished_or_blocked(pid, reversal) == "blocked"
                transaction.set_rollback(not commit)
            error = reversal.exception(timeout=20)
            if not commit:
                assert error is None
                assert EXAMINED_TABLES.isdisjoint(connection.introspection.table_names())
    finally:
        MigrationExecutor(connection).migrate(latest)
    if commit:
        assert type(row).objects.filter(pk=row.pk).exists(), "Committed audit evidence was lost"
        if evidence == "file":
            assert bytes(AuditFileBlob.objects.get(file=row).data) == LOG
        assert isinstance(error, DatabaseError) and "cannot be reversed" in str(error)


def assert_change_refused(queryset, *, message, **fields):
    with pytest.raises(DatabaseError, match=message), transaction.atomic():
        queryset.update(**fields)


def test_only_a_complete_removal_can_change_examined_history(running, aud, sup, make_ticket):
    row = add(aud, running, number=make_ticket().number)
    records = ExaminedRecord.objects.filter(pk=row.pk)
    when = timezone.now()
    removal = dict(removed_at=when, removed_by_id=sup.pk, removal_reason="Duplicate paperwork.")
    fixed = dict(
        id=row.pk + 1,
        audit_id=running.pk + 1,
        kind="capa",
        request_id=None,
        nonconformance_id=1,
        capa_id=1,
        document_id=1,
        version_id=1,
        link_id=uuid4(),
        note="Changed note",
        added_by_id=sup.pk,
        added_at=row.added_at - timedelta(minutes=1),
    )
    for column, replacement in fixed.items():
        assert_change_refused(
            records,
            message="only be removed once",
            **removal,
            **{column: replacement},
        )
    assert records.update(**removal) == 1
    for column, replacement in dict(
        removed_by_id=aud.pk, removed_at=when + timedelta(days=1), removal_reason="Edited"
    ).items():
        assert_change_refused(records, message="only be removed once", **{column: replacement})
    assert records.values("removed_at", "removed_by_id", "removal_reason").get() == removal


def test_only_a_complete_withdrawal_can_change_file_history(running, aud, sup):
    (item,) = add_file(aud, running)
    files = AuditFile.objects.filter(pk=item.pk)
    when = timezone.now()
    withdrawal = dict(
        withdrawn_at=when, withdrawn_by_id=sup.pk, withdrawal_reason="Replaced on the bench."
    )
    fixed = dict(
        id=item.pk + 1,
        audit_id=running.pk + 1,
        description="Different file",
        original_name="another-log.txt",
        extension="csv",
        content_type="text/csv",
        size=item.size + 1,
        sha256="1" * 64,
        scan_status="changed",
        added_by_id=sup.pk,
        added_at=item.added_at - timedelta(hours=1),
    )
    for column, replacement in fixed.items():
        assert_change_refused(
            files,
            message="only be withdrawn once",
            **withdrawal,
            **{column: replacement},
        )
    assert files.update(**withdrawal) == 1
    for column, replacement in dict(
        withdrawn_by_id=aud.pk, withdrawn_at=when + timedelta(days=1), withdrawal_reason="Edited"
    ).items():
        assert_change_refused(files, message="only be withdrawn once", **{column: replacement})
    assert files.values("withdrawn_at", "withdrawn_by_id", "withdrawal_reason").get() == withdrawal


def test_every_column_of_the_blob_and_download_is_fixed(running, aud, sup, client):
    (item,) = add_file(aud, running)
    client.force_login(sup)
    assert client.get(url("file-download", running.pk, item.pk)).status_code == 200
    download = AuditFileDownload.objects.get(audit=running)
    blob = AuditFileBlob.objects.filter(file=item)
    downloads = AuditFileDownload.objects.filter(pk=download.pk)
    for column, replacement in dict(file_id=item.pk + 1, data=b"Other log").items():
        assert_change_refused(blob, message="contents cannot be changed", **{column: replacement})
    fixed = dict(
        id=download.pk + 1,
        occurred_at=download.occurred_at - timedelta(days=1),
        account_id=aud.pk,
        audit_id=running.pk + 1,
        file_id=item.pk + 1,
        request_ref="another-reference",
    )
    original = downloads.values().get()
    for column, replacement in fixed.items():
        with pytest.raises(DatabaseError), transaction.atomic():
            downloads.update(**{column: replacement})
    assert downloads.values().get() == original
    assert bytes(blob.get().data)


def test_downloads_keep_the_audit_of_the_file_served(running, sup, make_audit, client):
    other = make_audit()
    go(
        services.state_independence,
        sup,
        other,
        reason="The work selected is outside my responsibilities.",
    )
    other = go(services.start, sup, other, reason="The audit team is ready to begin.")
    client.force_login(sup)
    files = []
    for audit in (running, other):
        (item,) = add_file(sup, audit)
        response = client.get(url("file-download", audit.pk, item.pk))
        assert response.status_code == 200
        files.append(item)

    for item in files:
        response = client.get(url("file-downloads", item.audit_id))
        assert response.status_code == 200
        (row,) = response.context["page_obj"].object_list
        assert row.account_id == sup.pk
        assert (row.file_id, row.audit_id) == (item.pk, item.audit_id)
        assert row.audit_id == row.file.audit_id


@pytest.mark.parametrize("retired", [False, True], ids=["current", "removed-and-withdrawn"])
def test_database_preserves_every_evidence_table_after_a_download(
    running, aud, sup, client, lis, retired
):
    row = go(
        services.link_examined_record,
        aud,
        running,
        **record_args(lis),
        reason="Cite the external evidence.",
    )
    (item,) = add_file(aud, running)
    client.force_login(sup)
    assert client.get(url("file-download", running.pk, item.pk)).status_code == 200
    download = AuditFileDownload.objects.get(file=item)
    if retired:
        go(services.remove_examined, aud, running, examined=row, reason="Duplicate on checklist.")
        go(services.withdraw_file, sup, running, audit_file=item, reason="Replaced on the bench.")

    for obj, diagnostic in (
        (row, "Records examined in an internal audit cannot be deleted"),
        (item, "Internal audit files cannot be deleted"),
        (item.blob, "file contents cannot be changed or deleted"),
        (download, "Historical records cannot be updated or deleted"),
    ):
        records = type(obj).objects.filter(pk=obj.pk)
        with pytest.raises(DatabaseError, match=diagnostic), transaction.atomic():
            records._raw_delete(using="default")
        assert records.exists()

    link = row.link
    links = type(link).objects.filter(pk=link.pk)
    assert_change_refused(links, message="keeps its record type", record_type="sample")
