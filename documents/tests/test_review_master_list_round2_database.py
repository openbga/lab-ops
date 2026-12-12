"""The reading guard's SQL contract, including real rows migrated from 0002."""

from contextlib import nullcontext

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core import signoffs
from documents.models import Version

from .test_master_list_round1_resolution import _sign
from .test_reading import PREVIOUS, add
from .test_reviews import fresh, new_document, submit

SIGNED = [
    pytest.param({"needs_reading": True}, id="signed-true"),
    pytest.param({"needs_reading": False}, id="signed-false"),
    pytest.param({"needs_reading": None}, id="signed-null"),
    pytest.param({}, id="absent"),
    pytest.param({"needs_reading": "false"}, id="string"),
]


def allowed(answer, fields):
    if "needs_reading" not in fields:
        return answer is not False
    return fields["needs_reading"] is answer


INSERT_APPROVED = """
    INSERT INTO documents_version
        (id, document_id, label, change_summary, state, original_name, extension, content_type,
         size, sha256, created_by_id, created_at, submitted_by_id, submitted_at,
         withdrawal_reason, needs_reading, approval_id)
    VALUES (%s, %s, 'A', 'First issue.', 'approved', %s, %s, %s, %s, %s, %s, now(), %s, now(),
            '', %s, %s)
"""


@pytest.mark.django_db
@pytest.mark.parametrize("signed", SIGNED)
@pytest.mark.parametrize("answer", [True, False, None], ids=["yes", "no", "null"])
def test_insert_of_an_approved_version(module_on, lead, director, team, pdf, signed, answer):
    document = new_document(lead, team)
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(pg_get_serial_sequence('documents_version', 'id'))")
        (version_pk,) = cursor.fetchone()
    version = Version(pk=version_pk, document=document)
    approval = _sign(director, version, **signed)
    assert signoffs.intact(approval)
    accepted = answer is not None and allowed(answer, signed)
    error = "records whether people need" if answer is None else "signed with"
    with nullcontext() if accepted else pytest.raises(DatabaseError, match=error):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                INSERT_APPROVED,
                [
                    version_pk,
                    document.pk,
                    pdf.name,
                    pdf.extension,
                    pdf.content_type,
                    pdf.size,
                    pdf.sha256,
                    lead.pk,
                    lead.pk,
                    answer,
                    approval.pk,
                ],
            )
    if accepted:
        saved = Version.objects.get(pk=version_pk)
        assert (saved.needs_reading, saved.approval_id) == (answer, approval.pk)
    else:
        assert not Version.objects.filter(pk=version_pk).exists()


def check_update(version, director, fields):
    approval = _sign(director, version, **fields)
    assert signoffs.intact(approval)
    answer = version.needs_reading
    accepted = allowed(answer, fields)
    with nullcontext() if accepted else pytest.raises(DatabaseError, match="signed with"):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE documents_version SET state = 'approved', approval_id = %s WHERE id = %s",
                [approval.pk, version.pk],
            )
    saved = fresh(version)
    assert saved.needs_reading is answer
    assert saved.approval_id == (approval.pk if accepted else None)
    assert saved.state == ("approved" if accepted else "in_review")


@pytest.mark.django_db
@pytest.mark.parametrize("signed", SIGNED)
@pytest.mark.parametrize("answer", [True, False], ids=["yes", "no"])
def test_attaching_an_approval_to_an_uploaded_version(
    module_on, lead, director, team, pdf, signed, answer
):
    document = new_document(lead, team)
    version = add(lead, document, pdf, needs_reading=answer)
    submit(lead, document, version)
    check_update(fresh(version), director, signed)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("signed", SIGNED)
def test_attaching_an_approval_to_a_genuine_pre_upgrade_version(
    module_on, lead, director, team, pdf, signed
):
    document = new_document(lead, team)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        apps = MigrationExecutor(connection).migrate(PREVIOUS).apps
        old = apps.get_model("documents", "Version").objects.create(
            document_id=document.pk,
            label="A",
            change_summary="First issue.",
            original_name=pdf.name,
            extension=pdf.extension,
            content_type=pdf.content_type,
            size=pdf.size,
            sha256=pdf.sha256,
            created_by_id=lead.pk,
        )
        MigrationExecutor(connection).migrate(latest)
        version = Version.objects.get(pk=old.pk)
        assert version.needs_reading is None
        submit(lead, document, version)
        check_update(fresh(version), director, signed)
        apps = MigrationExecutor(connection).migrate(PREVIOUS).apps
        back = apps.get_model("documents", "Version").objects.get(pk=old.pk)
        assert back.state == ("approved" if allowed(None, signed) else "in_review")
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db(transaction=True)
def test_default_applies_to_old_inserts_after_upgrade_and_blocks_downgrade(
    module_on, lead, team, pdf
):
    before = new_document(lead, team, "OLD-001")
    after = new_document(lead, team, "OLD-002")
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        apps = MigrationExecutor(connection).migrate(PREVIOUS).apps
        old_versions = apps.get_model("documents", "Version").objects
        fields = dict(
            label="A",
            change_summary="First issue.",
            original_name=pdf.name,
            extension=pdf.extension,
            content_type=pdf.content_type,
            size=pdf.size,
            sha256=pdf.sha256,
            created_by_id=lead.pk,
        )
        first = old_versions.create(document_id=before.pk, **fields)
        MigrationExecutor(connection).migrate(latest)
        second = old_versions.create(document_id=after.pk, **fields)
        with pytest.raises(DatabaseError, match="0003 cannot be reversed"):
            MigrationExecutor(connection).migrate(PREVIOUS)
        # The reversal stops at 0003, after later fields have already been removed.
        answers = Version.objects.values_list("needs_reading", flat=True)
        assert answers.get(pk=first.pk) is None
        assert answers.get(pk=second.pk) is True
    finally:
        MigrationExecutor(connection).migrate(latest)
