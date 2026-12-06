"""Round four: approval membership, successive signatures and PostgreSQL constraint timing."""

import json

import pytest
from django.db import DatabaseError, connection, transaction

from core import signoffs
from core.models import SignOff
from internal_audits import programme_services as ps
from internal_audits.models import ProgrammeItem
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_programme_services import add, approve, events, remove, write
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_programme_round3_storage import advance, store_receipt
from nonconformance.signing import NUMBER, _shaped

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("check_between", [False, True], ids=["at-commit", "check-between"])
def test_two_revisions_with_retirements_keep_the_signed_memberships(modules_on, sup, check_between):
    programme = write(sup)
    old = add(programme, sup)
    kept = add(programme, sup, area="Records")
    with transaction.atomic():
        approve(programme, sup)
        if check_between:
            connection.check_constraints()
        remove(programme, sup, old, reason="Retired after first approval.")
        temporary = add(programme, sup, area="Temporary bench")
        remove(programme, sup, temporary, reason="Withdrawn before approval.")
        new = add(programme, sup, area="New bench")
        approve(programme, sup)
    assert [fresh(it).approved_in for it in [old, kept, temporary, new]] == [1, 1, None, 2]
    assert [fresh(it).is_live for it in [old, kept, temporary, new]] == [False, True, False, True]
    approved = events(programme, "audit_programme.approved")
    assert approved.get(after__approved_revision=1).after["items_first_approved"] == sorted(
        [old.pk, kept.pk]
    )
    assert approved.get(after__approved_revision=2).after["items_first_approved"] == [new.pk]
    reader = browser(sup)
    for rev, members, retired in [
        (1, [(old.pk, 0), (kept.pk, 0)], []),
        (2, [(kept.pk, 1), (new.pk, 0)], [old.pk, temporary.pk]),
    ]:
        record = reader.get(url("programme-revision", programme.pk, rev)).context["facts"]
        assert [(it["id"], it["first_approved_in"]) for it in record["items"]] == members
        assert [it["id"] for it in record["removed"]] == retired


def test_failed_second_revision_rolls_back_only_its_savepoint(modules_on, sup):
    programme = write(sup)
    original = add(programme, sup)
    with transaction.atomic():
        approve(programme, sup)
        remove(programme, sup, original)
        first = add(programme, sup, area="Packing")
        last = add(programme, sup, area="Dispatch")
        facts = ps.approval_facts(fresh(programme))
        count = SignOff.objects.count()
        with (
            pytest.raises(DatabaseError, match="every item it signed as new"),
            transaction.atomic(),
        ):
            store_receipt(programme, sup, facts)
            advance(programme, 2)
            ProgrammeItem.objects.filter(pk=first.pk).update(approved_in=2)
            connection.check_constraints()
        assert SignOff.objects.count() == count
        assert fresh(programme).approved_revision == 1
        assert fresh(first).approved_in is None and fresh(last).approved_in is None
        approve(programme, sup)
    assert (
        fresh(original).approved_in == 1
        and fresh(first).approved_in == fresh(last).approved_in == 2
    )
    assert list(programme.approvals.order_by("number").values_list("number", flat=True)) == [1, 2]


def test_service_approval_keeps_distinct_large_integer_ids(modules_on, sup):
    programme = write(sup)
    # Adjacent bigint IDs above binary64's exact-integer range. Allocating the fixture IDs
    # explicitly leaves the database sequence unchanged.
    ids = [10**16, 10**16 + 1]
    for number, pk in enumerate(ids, start=1):
        ProgrammeItem.objects.create(
            pk=pk,
            programme=programme,
            number=number,
            area=f"Bench {number}",
            added_by=sup,
            reason="Annual review.",
            audits_due=1,
        )
    approve(programme, sup)
    assert list(programme.items.order_by("id").values_list("approved_in", flat=True)) == [1, 1]
    receipt = SignOff.objects.get(pk=programme.approvals.get().sign_off_id)
    assert signoffs.intact(receipt)
    facts = browser(sup).get(url("programme-revision", programme.pk, 1)).context["facts"]
    assert [item["id"] for item in facts["items"]] == ids


@pytest.mark.parametrize(
    "value,target",
    [
        (1, 1),
        (True, 1),
        ("1", 1),
        (1.0, 1),
        (1.25, 1),
        (10**16, 10**16),
        (10**16 + 1, 10**16),
        (float(10**16), 10**16),
        (2**63 - 1, 2**63 - 1),
    ],
    ids=[
        "integer",
        "boolean",
        "text",
        "decimal",
        "fraction",
        "large-integer",
        "neighbor",
        "exponent",
        "max-bigint",
    ],
)
def test_signed_item_id_kind_agrees_with_the_revision_reader(value, target):
    # Read-only. Use the JSON encoding the core signer uses, including its float notation.
    content = json.dumps({"record": {"items": [{"id": value}]}}, separators=(",", ":"))
    decoded = json.loads(content)["record"]["items"][0]["id"]
    expected = _shaped(decoded, NUMBER) and decoded == target
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT FROM internal_audits_signed_items(%s) AS item "
            "WHERE internal_audits_names_item(item, %s))",
            [content, target],
        )
        (matched,) = cursor.fetchone()
    assert matched == expected, (
        f"Signed id {json.dumps(value)}: SQL matched={matched}, revision reader matched={expected}"
    )


@pytest.mark.parametrize("field", ["revision", "programme"])
@pytest.mark.parametrize("wrong_kind", ["text", "boolean", "decimal"])
def test_receipt_insert_refuses_noninteger_programme_and_revision(
    modules_on, sup, field, wrong_kind
):
    programme = write(sup)
    item = add(programme, sup)
    facts = ps.approval_facts(fresh(programme))
    container, key = (facts, "revision") if field == "revision" else (facts["programme"], "id")
    original = container[key]
    container[key] = {"text": str(original), "boolean": True, "decimal": float(original)}[
        wrong_kind
    ]
    with pytest.raises(DatabaseError, match="next revision"), transaction.atomic():
        store_receipt(programme, sup, facts)
    assert not programme.approvals.exists() and fresh(item).approved_in is None
    assert fresh(programme).approved_revision == 0


def test_full_programme_can_be_reapproved_without_new_items(modules_on, sup):
    from internal_audits.tests.test_programme_services import update

    programme = write(sup)
    items = [add(programme, sup, area=f"Area {n}") for n in range(1, ps.ITEM_LIMIT + 1)]
    with transaction.atomic():
        approve(programme, sup)
        update(programme, sup, title="Revised programme", reason="Clarify title")
        approve(programme, sup)
    assert list(programme.items.order_by("number").values_list("approved_in", flat=True)) == [
        1
    ] * len(items)
    receipt = SignOff.objects.get(pk=programme.approvals.get(number=2).sign_off_id)
    second = signoffs.signed(receipt)["record"]["items"]
    assert [(entry["id"], entry["first_approved_in"]) for entry in second] == [
        (it.pk, 1) for it in items
    ]
    second_event = events(programme, "audit_programme.approved").get(after__approved_revision=2)
    assert second_event.after["items_first_approved"] == []


def test_inner_programme_id_must_match_even_when_revision_numbers_coincide(modules_on, sup):
    programme = write(sup)
    item = add(programme, sup)
    other = write(sup)
    add(other, sup, area="Dispatch")
    other_facts = ps.approval_facts(fresh(other))
    assert other_facts["revision"] == 1
    # A mismatched pair of records. The receipt's outer reference is correct, its facts belong
    # to the other programme. The insert guard applies before the deferred item checks.
    with pytest.raises(DatabaseError, match="next revision"), transaction.atomic():
        store_receipt(programme, sup, other_facts)
    assert not programme.approvals.exists() and fresh(item).approved_in is None
    approve(programme, sup)
    assert fresh(item).approved_in == 1


def test_empty_migration_round_trip_removes_and_reinstalls_item_helpers():
    from django.db.migrations.executor import MigrationExecutor

    from internal_audits.tests.test_review_programme_round1_upgrade import BEFORE

    def installed():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT to_regprocedure('internal_audits_signed_items(text)') IS NOT NULL, "
                # Adapted after review round 4: the helper reads json, keeping numbers as written.
                "to_regprocedure('internal_audits_names_item(json,bigint)') IS NOT NULL"
            )
            return cursor.fetchone()

    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        assert installed() == (True, True)
        MigrationExecutor(connection).migrate(BEFORE)
        assert installed() == (False, False)
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert installed() == (True, True)
