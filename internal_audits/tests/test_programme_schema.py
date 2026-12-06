# ruff: noqa: F811
"""The database guards of the audit programme (migration internal_audits 0003): nothing is
deleted, approvals never change, a removed item is frozen, a first approval stays, and an audit is
planned only from a live approved item. Each statement runs in its own savepoint and must be
refused by the database. Synthetic data only."""

import pytest
from django.db import DatabaseError, connection, transaction

from internal_audits.models import AuditCoverage, Programme, ProgrammeApproval, ProgrammeItem
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_programme_services import (  # noqa: F401  (fixtures and helpers)
    add,
    approve,
    approved,
    programme,
    remove,
)

pytestmark = pytest.mark.django_db


def refused(sql, params=()):
    with pytest.raises(DatabaseError):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)


def refused_orm(call):
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            call()


@pytest.fixture
def world(approved, aud, sup, make_audit):  # noqa: F811
    """Revision 1 approved with item 1; item 2 not yet approved; item 3 approved then removed
    in revision 2; one audit planned from item 1."""
    item1 = ProgrammeItem.objects.get(programme=approved, number=1)
    gone = add(approved, aud, area="Dropped")
    waiting = add(approved, aud, area="Waiting")
    return approved, item1, gone, waiting


def test_nothing_is_deleted(world, make_audit, aud):
    programme_, item, _gone, _waiting = world
    audit = make_audit(items=[item])
    row = AuditCoverage.objects.get(audit=audit)
    approval = ProgrammeApproval.objects.get(programme=programme_)
    refused("DELETE FROM internal_audits_auditcoverage WHERE id = %s", [row.pk])
    refused("DELETE FROM internal_audits_programmeapproval WHERE id = %s", [approval.pk])
    refused("DELETE FROM internal_audits_programmeitem WHERE id = %s", [item.pk])
    refused("DELETE FROM internal_audits_programme WHERE id = %s", [programme_.pk])
    assert AuditCoverage.objects.count() == 1 and Programme.objects.count() == 1
    assert ProgrammeItem.objects.count() == 3


def test_approval_rows_are_immutable(world):
    programme_ = world[0]
    approval = ProgrammeApproval.objects.get(programme=programme_)
    refused_orm(lambda: ProgrammeApproval.objects.filter(pk=approval.pk).update(number=5))
    refused_orm(lambda: ProgrammeApproval.objects.filter(pk=approval.pk).update(sign_off_id=1))
    assert fresh(approval).number == 1


def test_programme_number_and_creator_are_fixed(world, sup):
    programme_ = world[0]
    refused_orm(lambda: Programme.objects.filter(pk=programme_.pk).update(number="PRG-999999"))
    refused_orm(lambda: Programme.objects.filter(pk=programme_.pk).update(created_by=sup))
    assert fresh(programme_).number == programme_.number


def test_approved_revision_is_never_lowered(world, sup):
    programme_ = world[0]
    approve(programme_, sup)  # revision 2 (the added items)
    assert fresh(programme_).approved_revision == 2
    refused_orm(
        lambda: Programme.objects.filter(pk=programme_.pk).update(
            approved_revision=1, status="approved"
        )
    )
    assert fresh(programme_).approved_revision == 2
    # Raised only to the next approval written (review round 1): none for revision 3 yet.
    refused_orm(lambda: Programme.objects.filter(pk=programme_.pk).update(approved_revision=3))
    assert fresh(programme_).approved_revision == 2


def test_a_first_approval_stays_and_item_identity_is_fixed(world):
    programme_, item, _gone, waiting = world
    refused_orm(lambda: ProgrammeItem.objects.filter(pk=item.pk).update(approved_in=2))
    refused_orm(lambda: ProgrammeItem.objects.filter(pk=item.pk).update(approved_in=None))
    refused_orm(lambda: ProgrammeItem.objects.filter(pk=item.pk).update(number=9))
    other = Programme.objects.get(pk=programme_.pk)
    refused_orm(lambda: ProgrammeItem.objects.filter(pk=item.pk).update(programme_id=other.pk + 1))
    assert (fresh(item).approved_in, fresh(item).number) == (1, 1)
    # Set only to an approval written for its programme (review round 1): none for revision 2.
    refused_orm(lambda: ProgrammeItem.objects.filter(pk=waiting.pk).update(approved_in=2))
    assert fresh(waiting).approved_in is None


def test_a_removed_item_is_frozen(world, aud):
    programme_, _item, gone, _waiting = world
    remove(programme_, aud, gone, reason="Out of scope.")
    refused_orm(lambda: ProgrammeItem.objects.filter(pk=gone.pk).update(area="Changed"))
    refused_orm(lambda: ProgrammeItem.objects.filter(pk=gone.pk).update(removal_reason="Other"))
    refused_orm(
        lambda: ProgrammeItem.objects.filter(pk=gone.pk).update(
            removed_at=None, removed_by=None, removal_reason=""
        )
    )
    assert fresh(gone).area == "Dropped"


def test_coverage_only_from_a_live_approved_item(world, make_audit, aud, sup):
    programme_, item, gone, waiting = world
    audit = make_audit()
    refused_orm(lambda: AuditCoverage.objects.create(audit=audit, item=waiting, added_by=sup))
    AuditCoverage.objects.create(audit=audit, item=item, added_by=sup)
    approve(programme_, sup)
    removed = remove(programme_, aud, gone, reason="Out of scope.")
    refused_orm(lambda: AuditCoverage.objects.create(audit=audit, item=removed, added_by=sup))
    assert AuditCoverage.objects.filter(audit=audit).count() == 1


def test_coverage_is_taken_off_once_and_never_edited(world, make_audit, sup):
    _programme, item, _gone, _waiting = world
    audit = make_audit(items=[item])
    row = AuditCoverage.objects.get(audit=audit)
    from django.utils import timezone

    refused_orm(lambda: AuditCoverage.objects.filter(pk=row.pk).update(item=world[3]))
    refused_orm(lambda: AuditCoverage.objects.filter(pk=row.pk).update(added_by=None))
    refused_orm(lambda: AuditCoverage.objects.filter(pk=row.pk).update(removed_at=None))
    AuditCoverage.objects.filter(pk=row.pk).update(removed_at=timezone.now(), removed_by=sup)
    refused_orm(lambda: AuditCoverage.objects.filter(pk=row.pk).update(removed_at=timezone.now()))
    assert fresh(row).removed_at is not None


def test_the_same_item_is_not_live_twice_on_an_audit(world, make_audit, sup):
    _programme, item, _gone, _waiting = world
    audit = make_audit(items=[item])
    refused_orm(lambda: AuditCoverage.objects.create(audit=audit, item=item, added_by=sup))
