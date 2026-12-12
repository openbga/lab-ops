"""PostgreSQL must retain declaration history even when a caller bypasses services."""

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core import signoffs
from documents.services import add_months
from training.declarations import signing
from training.declarations.models import (
    DeclarationAssignment,
    DeclarationResponse,
    DeclarationReview,
)

from .test_declarations_services import FACTS, issue, review, sign, stop

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def test_assignment_identity_schedule_and_stop_are_protected(admin, tech, lead):
    item = issue(admin, tech)[0]
    rows = DeclarationAssignment.objects.filter(pk=item.pk)
    for changes in (
        {"id": item.pk + 1},
        {"person": lead},
        {"created_by": lead},
        {"statement": "New wording"},
        {"title": "Another title"},
        {"repeat_months": 1},
        {"first_due_on": add_months(item.first_due_on, 1)},
    ):
        with pytest.raises(DatabaseError, match="Invalid declaration change"), transaction.atomic():
            rows.update(revision=2, **changes)
    with pytest.raises(DatabaseError, match="Cannot discard"), transaction.atomic():
        rows.delete()
    with pytest.raises(DatabaseError, match="declaration_active_title"), transaction.atomic():
        DeclarationAssignment.objects.create(
            person=tech,
            created_by=lead,
            next_due_on=item.first_due_on,
            **(FACTS | {"title": item.title.upper()}),
        )
    with pytest.raises(DatabaseError, match="Missing personnel history"), transaction.atomic():
        rows.update(revision=2)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS declaration_revision IMMEDIATE")
    stopped = stop(admin, item)
    with pytest.raises(DatabaseError, match="stopped"), transaction.atomic():
        rows.update(revision=stopped.revision + 1, stop_reason="Different reason")


def test_responses_and_reviews_are_immutable_and_attributed(admin, tech):
    item = issue(admin, tech)[0]
    first = sign(item, "Supplier adviser.")
    second = sign(first.assignment, reason="The advisory work ended.")
    for response, reviewer in [(first, tech), (second, admin)]:
        with pytest.raises(DatabaseError, match="different reviewer"), transaction.atomic():
            DeclarationReview.objects.create(response=response, reviewed_by=reviewer, note="Read.")
    with pytest.raises(DatabaseError, match="history and schedule"), transaction.atomic():
        DeclarationReview.objects.create(response=first, reviewed_by=admin, note="Unrecorded.")
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS declaration_review_progress IMMEDIATE")
    review(admin, second.assignment, first)
    with pytest.raises(DatabaseError), transaction.atomic():
        DeclarationReview.objects.create(response=first, reviewed_by=admin, note="Second review.")
    for model in (DeclarationReview, DeclarationResponse):
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            model.objects.update(id=100001)
        with (
            pytest.raises(DatabaseError, match="append-only"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"DELETE FROM {connection.ops.quote_name(model._meta.db_table)}")
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_database_rejects_mismatched_receipts_and_missing_early_reason(admin, tech):
    item = issue(admin, tech)[0]
    first = sign(item)
    facts = {
        "assignment": first.assignment,
        "due_on": first.next_due_on,
        "signed_on": first.signed_on,
        "next_due_on": first.next_due_on,
        "has_interest": False,
    }
    for signer, changes, message in (
        (admin, {}, "signature or dates"),
        (tech, {"due_on": first.signed_on}, "signature or dates"),
        (tech, {"next_due_on": add_months(first.next_due_on, 1)}, "signature or dates"),
        (tech, {}, "requires a reason"),
        (tech, {"reason": "Update.", "disclosure": "Undeclared."}, "declaration_disclosure"),
    ):
        with pytest.raises(DatabaseError, match=message), transaction.atomic():
            receipt = signoffs.sign(
                signer=signer,
                meaning=signing.MEANING,
                kind=signing.KIND,
                record_type=signing.RECORD_TYPE,
                record_id=item.pk,
                record_revision=first.assignment.revision,
                contributors=set(),
                facts={},
            )
            DeclarationResponse.objects.create(sign_off=receipt, **(facts | changes))


@pytest.mark.django_db(transaction=True)
def test_migration_cannot_discard_declarations(admin, tech):
    item = issue(admin, tech)[0]
    with pytest.raises(DatabaseError, match="Cannot reverse training 0004"), transaction.atomic():
        MigrationExecutor(connection).migrate([("training", "0003_personnel")])
    assert DeclarationAssignment.objects.get() == item
