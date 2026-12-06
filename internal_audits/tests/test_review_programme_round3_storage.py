"""Approval membership and deferred checks at the transaction boundaries used by the application."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction

from core import signoffs
from core.models import SignOff
from internal_audits import programme_services as ps
from internal_audits import selectors
from internal_audits.models import AuditCoverage, Programme, ProgrammeApproval, ProgrammeItem
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_programme_services import add, approve, remove, write
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_examined_round1_seed import seed as seed
from internal_audits.tests.test_review_programme_round2_approval import signature

pytestmark = pytest.mark.django_db(transaction=True)


def store_receipt(programme, signer, facts):
    receipt = signature(programme, signer, facts)
    return ProgrammeApproval.objects.create(
        programme=programme, number=fresh(programme).approved_revision + 1, sign_off_id=receipt.pk
    )


def advance(programme, number):
    Programme.objects.filter(pk=programme.pk).update(status="approved", approved_revision=number)


def test_two_approvals_in_one_transaction_and_after_constraint_check(modules_on, sup):
    programme = write(sup)
    original = add(programme, sup, area='A "quoted" bench', processes="Δ handling\\storage")
    removed = add(programme, sup, area="Old bench")
    remove(programme, sup, removed)
    with transaction.atomic():
        approve(programme, sup)
        # Keep the revision-one check pending until the programme has already reached two.
        second = add(programme, sup, area="Bench 🧪")
        approve(programme, sup)
        connection.check_constraints()
        third = add(programme, sup, area="New room")
        approve(programme, sup)
    assert fresh(programme).approved_revision == 3
    assert [fresh(it).approved_in for it in [original, second, third, removed]] == [1, 2, 3, None]
    reader = browser(sup)
    for rev, ids in [
        (1, [original.pk]),
        (2, [original.pk, second.pk]),
        (3, [original.pk, second.pk, third.pk]),
    ]:
        facts = reader.get(url("programme-revision", programme.pk, rev)).context["facts"]
        assert [item["id"] for item in facts["items"]] == ids
        assert [item["id"] for item in facts["removed"]] == [removed.pk]


def test_constraint_check_targets_the_receipts_own_programme_and_rolls_back(modules_on, sup):
    accepted = write(sup)
    add(accepted, sup)
    approve(accepted, sup)
    draft = write(sup)
    waiting = add(draft, sup)
    count = SignOff.objects.count()
    with pytest.raises(DatabaseError, match="commits with its programme"), transaction.atomic():
        store_receipt(draft, sup, ps.approval_facts(fresh(draft)))
        connection.check_constraints()
    assert SignOff.objects.count() == count and not draft.approvals.exists()
    assert fresh(waiting).approved_in is None and fresh(draft).approved_revision == 0
    approve(draft, sup)
    assert fresh(waiting).approved_in == 1 and accepted.approvals.count() == 1


def test_savepoint_rollback_cancels_pending_approval_check(modules_on, sup):
    programme = write(sup)
    item = add(programme, sup)
    with transaction.atomic():
        with transaction.atomic():
            rolled_back = store_receipt(programme, sup, ps.approval_facts(fresh(programme)))
            transaction.set_rollback(True)
        connection.check_constraints()
        approve(programme, sup)
    assert programme.approvals.get().pk != rolled_back.pk and fresh(item).approved_in == 1


@pytest.mark.parametrize("mismatch", ["removed-only", "text-id", "other-item"])
def test_item_marker_needs_a_matching_live_item_id_in_signed_facts(modules_on, sup, mismatch):
    programme = write(sup)
    item = add(programme, sup)
    another = add(programme, sup, area="Other room")
    facts = ps.approval_facts(fresh(programme))
    if mismatch == "removed-only":
        facts["removed"] = [facts["items"].pop(0)]
    elif mismatch == "text-id":
        facts["items"][0]["id"] = str(item.pk)
    else:
        facts["items"] = [facts["items"][1]]
    if mismatch == "text-id":
        # Adapted after review round 3: an approval commits only with every item it signed as new
        # approved in it, and one named by a text id can never be, so the whole write is refused.
        with pytest.raises(DatabaseError), transaction.atomic():
            store_receipt(programme, sup, facts)
            advance(programme, 1)
            ProgrammeItem.objects.filter(pk=another.pk).update(approved_in=1)
            with pytest.raises(DatabaseError, match="that signed it"), transaction.atomic():
                ProgrammeItem.objects.filter(pk=item.pk).update(approved_in=1)
            connection.check_constraints()
        assert not programme.approvals.exists() and fresh(another).approved_in is None
        return
    with transaction.atomic():
        store_receipt(programme, sup, facts)
        advance(programme, 1)
        ProgrammeItem.objects.filter(pk=another.pk).update(approved_in=1)
        with pytest.raises(DatabaseError, match="that signed it"), transaction.atomic():
            ProgrammeItem.objects.filter(pk=item.pk).update(approved_in=1)
    assert fresh(item).approved_in is None and fresh(another).approved_in == 1


def test_a_complete_signed_revision_commits_with_all_new_items_approved(modules_on, sup):
    programme = write(sup)
    first = add(programme, sup)
    second = add(programme, sup, area="Packing")
    # Model a partial direct write of a genuine two-item approval. An atomic rejection is valid.
    try:
        with transaction.atomic():
            store_receipt(programme, sup, ps.approval_facts(fresh(programme)))
            ProgrammeItem.objects.filter(pk=first.pk).update(approved_in=1)
            advance(programme, 1)
    except DatabaseError:
        assert not programme.approvals.exists() and fresh(first).approved_in is None
        return
    revision = browser(sup).get(url("programme-revision", programme.pk, 1))
    signed = revision.context["facts"]["items"]
    assert [entry["id"] for entry in signed] == [first.pk, second.pk]
    assert [entry["first_approved_in"] for entry in signed] == [0, 0]
    markers = [fresh(first).approved_in, fresh(second).approved_in]
    offered = selectors.plannable_items(programme.period_to).filter(pk=second.pk).exists()
    if markers[1] is None:
        add(programme, sup, area="One more bench")
        approve(programme, sup)
        later = browser(sup).get(url("programme-revision", programme.pk, 2)).context["facts"]
        assert next(it for it in later["items"] if it["id"] == second.pk)["first_approved_in"] == 0
        assert fresh(second).approved_in == 2
    assert (markers, offered) == ([1, 1], True), (
        "Revision 1 signed both new items, but only one is available for planning"
    )


@pytest.mark.parametrize("defect", ["wrong-revision", "floating-point-id"])
def test_a_revision_withheld_by_the_reader_cannot_supply_first_approval(modules_on, sup, defect):
    programme = write(sup)
    item = add(programme, sup)
    facts = ps.approval_facts(fresh(programme))
    if defect == "wrong-revision":
        facts["revision"] = 2
    else:
        facts["items"][0]["id"] = float(item.pk)
    try:
        with transaction.atomic():
            store_receipt(programme, sup, facts)
            ProgrammeItem.objects.filter(pk=item.pk).update(approved_in=1)
            advance(programme, 1)
    except DatabaseError:
        return
    page = browser(sup).get(url("programme-revision", programme.pk, 1))
    assert page.context["facts"] is None
    offered = selectors.plannable_items(programme.period_to).filter(pk=item.pk).exists()
    assert not offered, "The revision is withheld as unsigned, but its item is offered for planning"


def test_demo_reset_drains_pending_approval_checks_before_truncation(seed, monkeypatch):
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    with transaction.atomic():
        seed()
        assert Programme.objects.get().approved_revision == 2
        call_command("reset_demo", interactive=False, stdout=StringIO(), verbosity=0)
        connection.check_constraints()
    programme = Programme.objects.get()
    assert programme.approved_revision == 2
    assert list(programme.items.order_by("number").values_list("approved_in", flat=True)) == [
        1,
        1,
        1,
        1,
        2,
    ]
    assert AuditCoverage.objects.filter(removed_at__isnull=True).count() == 4
    for revision in programme.approvals.all():
        signed = SignOff.objects.get(pk=revision.sign_off_id)
        assert signoffs.intact(signed)
        assert signoffs.signed(signed)["record"]["revision"] == revision.number
