# ruff: noqa: F811
"""An audit's plan and the programme: the items an audit is planned from (create_audit and
update_plan `items`), what the plan keeps when an item is removed, the plan payload and the plan
fixed once the report is signed. Synthetic data only."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from attachments.inspection import inspect_bytes
from core.models import AuditEvent
from internal_audits import services
from internal_audits.models import AuditCoverage, AuditStatus
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.test_programme_services import (  # noqa: F401  (fixtures and helpers)
    add,
    approve,
    approved,
    programme,
    remove,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def items(approved, aud, sup):  # noqa: F811
    """(approved item 1, approved item 2, waiting item 3), in a programme approved as revision 2
    for the first two."""
    first = approved.items.get(number=1)
    second = add(approved, aud, area="Reporting")
    approve(approved, sup)
    waiting = add(approved, aud, area="Waiting")
    return fresh(first), fresh(second), waiting


def replan(audit, actor, plan_args, items, **changes):
    values = {
        **plan_args,
        "reason": "Plan the approved items.",
        "lead": actor,
        "auditors": [],
        "items": items,
        **changes,
    }
    return go(services.update_plan, actor, audit, **values)


def on_plan(audit):
    return sorted(services.live_coverage(audit).values_list("item_id", flat=True))


def test_create_audit_from_approved_items(items, make_audit):
    first, second, _waiting = items
    audit = make_audit(items=[second, first.pk, first])
    assert on_plan(audit) == [first.pk, second.pk]
    assert services.plan_payload(audit)["programme_item_ids"] == [first.pk, second.pk]


def test_an_audit_needs_no_item(items, make_audit):
    audit = make_audit()
    assert on_plan(audit) == []
    assert services.plan_payload(audit)["programme_item_ids"] == []


def test_the_created_event_records_the_item_ids(items, make_audit):
    audit = make_audit(items=[items[0]])
    event = AuditEvent.objects.get(action="internal_audit.created", object_id=str(audit.pk))
    assert event.after["programme_item_ids"] == [items[0].pk]


def test_unapproved_removed_or_unknown_item_is_refused_on_create(items, make_audit, aud):
    first, _second, waiting = items
    with pytest.raises(ValidationError) as caught:
        make_audit(items=[waiting])
    assert "items" in caught.value.error_dict
    removed = remove(first.programme, aud, first)
    with pytest.raises(ValidationError):
        make_audit(items=[removed])
    with pytest.raises(ValidationError):
        make_audit(items=[first.pk + 10_000])
    with pytest.raises(ValidationError):
        make_audit(items=[items[1], waiting])
    assert not AuditCoverage.objects.exists()


def test_unapproved_item_is_refused_on_update(items, make_audit, plan_args, sup):
    audit = make_audit()
    with pytest.raises(ValidationError) as caught:
        replan(audit, sup, plan_args, [items[2]])
    assert "items" in caught.value.error_dict
    assert on_plan(audit) == []


def test_a_new_removed_item_is_refused_but_a_planned_one_stays(
    items, make_audit, plan_args, sup, aud
):
    first, second, _waiting = items
    audit = make_audit(items=[first])
    remove(first.programme, aud, first, reason="Out of scope.")
    remove(first.programme, aud, second, reason="Out of scope.")
    with pytest.raises(ValidationError):
        replan(audit, sup, plan_args, [first, second])
    # Kept: the plan names it already; another change goes through.
    audit = replan(audit, sup, plan_args, [first], title="Receiving area audit (retitled)")
    assert on_plan(audit) == [first.pk]
    assert fresh(audit).title.endswith("(retitled)")


def test_taking_an_item_off_keeps_its_row(items, make_audit, plan_args, sup):
    first, second, _waiting = items
    audit = make_audit(items=[first, second])
    replan(audit, sup, plan_args, [second])
    assert on_plan(audit) == [second.pk]
    row = AuditCoverage.objects.get(audit=audit, item=first)
    assert row.removed_at is not None and row.removed_by == sup
    assert AuditCoverage.objects.filter(audit=audit).count() == 2
    event = AuditEvent.objects.filter(
        action="internal_audit.plan_updated", object_id=str(audit.pk)
    ).latest("pk")
    assert event.before["programme_item_ids"] == [first.pk, second.pk]
    assert event.after["programme_item_ids"] == [second.pk]


def test_an_item_taken_off_and_named_again_gets_a_new_row(items, make_audit, plan_args, sup):
    first = items[0]
    audit = make_audit(items=[first])
    replan(audit, sup, plan_args, [])
    replan(audit, sup, plan_args, [first])
    assert on_plan(audit) == [first.pk]
    assert AuditCoverage.objects.filter(audit=audit, item=first).count() == 2


def test_a_plan_with_the_same_items_is_unchanged(items, make_audit, plan_args, sup):
    audit = make_audit(items=[items[0]])
    with pytest.raises(ValidationError):
        replan(audit, sup, plan_args, [items[0]])


def test_only_audit_staff_name_items(items, make_audit, tech):
    with pytest.raises(PermissionDenied):
        make_audit(creator=tech, items=[items[0]])


# ------------------------------------------------------------------------------ after the report


@pytest.fixture
def reported(items, make_audit, aud, sup, make_ticket):
    audit = make_audit(auditors=[aud], items=[items[0]])
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    audit = go(services.start, sup, audit, reason="The audit team is ready to begin.")
    go(
        services.add_examined,
        aud,
        audit,
        kind="ticket",
        number=make_ticket().number,
        note="Looked at it.",
        reason="Support the audit conclusions.",
    )
    go(
        services.add_files,
        aud,
        audit,
        description="Balance log",
        files=[inspect_bytes("balance-log.txt", b"08:00 ok\n")],
        reason="Keep the supporting evidence.",
    )
    audit = prepare_and_sign(sup, audit, summary="Receiving is in order.")
    assert audit.status == AuditStatus.REPORTED
    return audit


def test_the_plan_is_fixed_after_the_report(reported, items, plan_args, sup, aud):
    with pytest.raises((ValidationError, PermissionDenied)):
        replan(reported, sup, plan_args, [items[0], items[1]], auditors=[aud])
    with pytest.raises((ValidationError, PermissionDenied)):
        replan(reported, sup, plan_args, [], auditors=[aud])
    assert on_plan(reported) == [items[0].pk]


def test_the_database_fixes_coverage_after_the_report(reported, items, sup):
    with pytest.raises(DatabaseError), transaction.atomic():
        AuditCoverage.objects.create(audit=reported, item=items[1], added_by=sup)
    row = AuditCoverage.objects.get(audit=reported, item=items[0])
    with pytest.raises(DatabaseError), transaction.atomic():
        AuditCoverage.objects.filter(pk=row.pk).update(removed_at=timezone.now(), removed_by=sup)
    assert fresh(row).removed_at is None
