"""Signed revision contents, first-approval identity and PostgreSQL insert guards."""

from datetime import date

import pytest
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from core import signoffs
from core.models import SignOff, SignOffMeaning
from internal_audits import programme_services as ps
from internal_audits import selectors
from internal_audits.models import AuditCoverage, Programme, ProgrammeApproval, ProgrammeItem
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_pages import main, url
from internal_audits.tests.test_programme_services import add, approve, remove, write
from internal_audits.tests.test_review_audits_round1_forms import browser

pytestmark = pytest.mark.django_db


def signature(programme, signer, facts, **changes):
    args = dict(
        record_type=ps.SIGNED_RECORD, record_id=programme.pk, meaning=SignOffMeaning.APPROVED
    )
    return signoffs.sign(signer=signer, facts=facts, **{**args, **changes})


@pytest.mark.parametrize(
    "defect",
    [
        "missing-area",
        "number-boolean",
        "string-factors",
        "short-day",
        "naive-removal",
        "blank-removal-reason",
        "no-live-items",
    ],
)
def test_incomplete_signed_content_is_withheld_on_both_pages(modules_on, sup, tech, defect):
    programme = write(sup)
    add(programme, sup)
    remove(programme, sup, add(programme, sup, area="Old room"))
    facts = ps.approval_facts(fresh(programme))
    if defect == "missing-area":
        del facts["items"][0]["area"]
    elif defect == "number-boolean":
        facts["items"][0]["audits_due"] = True
    elif defect == "string-factors":
        facts["items"][0]["factors"] = "Changes"
    elif defect == "short-day":
        facts["programme"]["period_to"] = "20271231"
    elif defect == "naive-removal":
        facts["removed"][0]["removed_at"] = "2026-12-01T12:00:00"
    elif defect == "blank-removal-reason":
        facts["removed"][0]["reason"] = "  "
    else:
        facts["items"] = []
    receipt = signature(programme, sup, facts)
    assert signoffs.intact(receipt)
    ProgrammeApproval.objects.create(programme=programme, number=1, sign_off_id=receipt.pk)
    # Adapted after review round 2: an approval commits only with its programme advanced to it,
    # and (round 3) with every item it signed as new approved in it.
    Programme.objects.filter(pk=programme.pk).update(approved_revision=1, status="approved")
    signed_new = [
        entry.get("id")
        for entry in (facts["items"] if isinstance(facts["items"], list) else [])
        if entry.get("first_approved_in") == 0
    ]
    ProgrammeItem.objects.filter(programme=programme, pk__in=signed_new).update(approved_in=1)
    reader = browser(tech)
    detail = reader.get(url("programme-detail", programme.pk))
    assert not detail.context["approvals"][0].holds
    revision = reader.get(url("programme-revision", programme.pk, 1))
    assert revision.context["facts"] is None
    assert "Does not match what was signed" in main(revision)


@pytest.mark.parametrize("day", [date.min, date.max])
def test_genuine_signed_edge_dates_and_optional_fields_remain_readable(
    modules_on, aud, sup, tech, day
):
    programme = write(aud, period_from=day, period_to=day)
    item = add(programme, aud, processes="", requirements="", factors=[])
    retired = add(programme, aud, area="Old room")
    approve(programme, sup)
    remove(programme, aud, retired)
    facts = ps.approval_facts(fresh(programme))
    approve(programme, sup)
    name_when_signed = signoffs.name_of(sup)
    sup.last_name = "New surname"
    sup.save(update_fields=["last_name"])
    reader = browser(tech)
    detail = reader.get(url("programme-detail", programme.pk))
    assert [(row.number, row.holds) for row in detail.context["approvals"]] == [
        (2, True),
        (1, True),
    ]
    revision = reader.get(url("programme-revision", programme.pk, 2))
    assert revision.context["facts"] == facts
    assert revision.context["sign_off"].signer_name == name_when_signed
    assert facts["items"][0]["id"] == item.pk and facts["removed"][0]["id"] == retired.pk


@pytest.mark.django_db(transaction=True)
def test_first_approval_identifies_a_signed_item(modules_on, sup):
    programme = write(sup)
    first = add(programme, sup)
    approve(programme, sup)
    late = add(programme, sup, area="New bench")
    receipt = SignOff.objects.get(pk=programme.approvals.get(number=1).sign_off_id)
    signed_ids = [item["id"] for item in signoffs.signed(receipt)["record"]["items"]]
    assert signed_ids == [first.pk]
    try:
        with transaction.atomic():
            ProgrammeItem.objects.filter(pk=late.pk).update(approved_in=1)
    except DatabaseError:
        pass
    offered = selectors.plannable_items(programme.period_to).filter(pk=late.pk).exists()
    assert (fresh(late).approved_in, offered) == (None, False), (
        "An item absent from signed revision 1 was marked approved in it and offered on plans"
    )


@pytest.mark.parametrize(
    "case",
    [
        "approved-programme",
        "approved-item",
        "removed-item",
        "removed-coverage",
        "future-revision",
        "foreign-signature",
        "wrong-meaning",
        "wrong-record-type",
    ],
)
def test_new_database_guards_reject_invalid_insertions(modules_on, sup, make_audit, case):
    programme = write(sup)
    item = add(programme, sup)
    if case == "approved-programme":
        with pytest.raises(DatabaseError, match="new audit programme"), transaction.atomic():
            Programme.objects.create(
                title=programme.title,
                period_from=programme.period_from,
                period_to=programme.period_to,
                approach=programme.approach,
                created_by=sup,
                status="approved",
                approved_revision=1,
            )
    elif case in {"approved-item", "removed-item"}:
        state = (
            {"approved_in": 1}
            if case == "approved-item"
            else {"removed_at": timezone.now(), "removed_by": sup, "removal_reason": "Retired."}
        )
        with pytest.raises(DatabaseError, match="new programme item"), transaction.atomic():
            ProgrammeItem.objects.create(
                programme=programme,
                number=2,
                area="New bench",
                reason="Annual review.",
                audits_due=1,
                added_by=sup,
                **state,
            )
    elif case == "removed-coverage":
        approve(programme, sup)
        audit = make_audit()
        with (
            pytest.raises(DatabaseError, match="new programme item on a plan"),
            transaction.atomic(),
        ):
            AuditCoverage.objects.create(
                audit=audit, item=item, added_by=sup, removed_by=sup, removed_at=timezone.now()
            )
    else:
        changes = {}
        if case == "foreign-signature":
            changes["record_id"] = write(sup).pk
        elif case == "wrong-meaning":
            changes["meaning"] = SignOffMeaning.REVIEWED
        elif case == "wrong-record-type":
            changes["record_type"] = "internal_audits.audit"
        receipt = signature(programme, sup, ps.approval_facts(fresh(programme)), **changes)
        with pytest.raises(DatabaseError, match="next revision"), transaction.atomic():
            ProgrammeApproval.objects.create(
                programme=programme,
                number=2 if case == "future-revision" else 1,
                sign_off_id=receipt.pk,
            )


@pytest.mark.django_db(transaction=True)
def test_committed_approval_receipt_agrees_with_programme_revision(modules_on, sup):
    programme = write(sup)
    add(programme, sup)
    try:
        with transaction.atomic():
            receipt = signature(programme, sup, ps.approval_facts(fresh(programme)))
            ProgrammeApproval.objects.create(programme=programme, number=1, sign_off_id=receipt.pk)
    except DatabaseError:
        pass
    stored = list(programme.approvals.values_list("number", flat=True))
    if stored:
        # A committed approval is already readable. The parent must identify the same revision.
        page = browser(sup).get(url("programme-revision", programme.pk, 1))
        assert page.context["facts"]["revision"] == 1
    last_revision = fresh(programme).approved_revision
    constraint = None
    if stored and last_revision < max(stored):
        try:
            approve(programme, sup)
        except IntegrityError as exc:
            constraint = exc.__cause__.diag.constraint_name
    assert (last_revision, constraint) == (max(stored, default=0), None), (
        f"Page shows revision {stored}, programme says {last_revision}, constraint {constraint}"
    )
