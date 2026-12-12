"""Audit programme services: who may write, item and approve, the stale and reason rules, the
status cycle, what an approval signs and the audit events. Synthetic data only."""

from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404

from core.models import AuditEvent, LabModule, SignOff
from internal_audits import programme_services as ps
from internal_audits.models import (
    Programme,
    ProgrammeApproval,
    ProgrammeItem,
    ProgrammeStatus,
)
from internal_audits.tests.conftest import fresh
from nonconformance.signing import SIGNED_CHANGED

pytestmark = pytest.mark.django_db

START, END = date(2027, 1, 1), date(2027, 12, 31)
APPROACH = "Horizontal and vertical audits; the quality lead reports to the director."


def write(actor, **changes):
    values = {
        "title": "Programme 2027",
        "period_from": START,
        "period_to": END,
        "approach": APPROACH,
        **changes,
    }
    return ps.create_programme(actor=actor, **values)


def item_values(**changes):
    return {
        "area": "Receiving",
        "processes": "Receipt",
        "requirements": "SOP-TEST-001",
        "audits_due": 2,
        "factors": ["importance"],
        "reason": "High volume.",
        **changes,
    }


def add(programme, actor, **changes):
    return ps.add_item(
        actor=actor,
        programme=programme,
        expected_revision=fresh(programme).revision,
        **item_values(**changes),
    )


def edit(programme, actor, item, **changes):
    changes.setdefault("change_reason", "Adjust the planned coverage.")
    return ps.update_item(
        actor=actor,
        programme=programme,
        expected_revision=fresh(programme).revision,
        item=item,
        **item_values(**changes),
    )


def remove(programme, actor, item, reason="No longer in scope."):
    return ps.remove_item(
        actor=actor,
        programme=programme,
        expected_revision=fresh(programme).revision,
        item=item,
        reason=reason,
    )


def approve(programme, signer, **changes):
    values = {
        "password_hash": fresh(signer).password,
        "reason": "Reviewed the programme coverage.",
        **changes,
    }
    return ps.approve(
        actor=signer,
        programme=programme,
        expected_revision=fresh(programme).revision,
        **values,
    )


def update(programme, actor, **changes):
    values = {
        "reason": "Adjust the programme scope.",
        "title": "Programme 2027",
        "period_from": START,
        "period_to": END,
        "approach": APPROACH,
        **changes,
    }
    return ps.update_programme(
        actor=actor, programme=programme, expected_revision=fresh(programme).revision, **values
    )


@pytest.fixture
def programme(modules_on, aud):
    return write(aud)


@pytest.fixture
def approved(programme, aud, sup):
    """Revision 1 approved with item 1."""
    add(programme, aud)
    approve(programme, sup)
    return fresh(programme)


def events(programme, action=None):
    found = AuditEvent.objects.filter(object_type=ps.SIGNED_RECORD, object_id=str(programme.pk))
    return found.filter(action=action) if action else found


# ------------------------------------------------------------------------------ who


@pytest.mark.parametrize("who", ["sup", "aud", "aud2", "admin"])
def test_audit_staff_write_a_programme(modules_on, request, who):
    user = request.getfixturevalue(who)
    created = write(user)
    assert created.number == f"PRG-{created.pk:06d}"
    assert created.status == ProgrammeStatus.DRAFT
    assert created.approved_revision == 0 and created.created_by == user


@pytest.mark.parametrize("who", ["tech", "agent", "manager", "portal", "no_role"])
def test_others_do_not_write_a_programme(modules_on, request, who):
    with pytest.raises(PermissionDenied):
        write(request.getfixturevalue(who))
    assert not Programme.objects.exists()


@pytest.mark.parametrize("who", ["tech", "agent", "manager", "portal", "no_role"])
def test_others_do_not_change_items_or_details(programme, aud, request, who):
    user = request.getfixturevalue(who)
    item = add(programme, aud)
    with pytest.raises(PermissionDenied):
        add(programme, user)
    with pytest.raises(PermissionDenied):
        edit(programme, user, item, area="Elsewhere")
    with pytest.raises(PermissionDenied):
        remove(programme, user, item)
    with pytest.raises(PermissionDenied):
        update(programme, user, title="Another title")
    assert fresh(item).area == "Receiving" and fresh(programme).title == "Programme 2027"


@pytest.mark.parametrize("who", ["aud", "tech", "agent", "manager", "portal", "no_role"])
def test_only_a_supervisor_approves(programme, aud, request, who):
    add(programme, aud)
    with pytest.raises(PermissionDenied):
        approve(programme, request.getfixturevalue(who))
    assert fresh(programme).approved_revision == 0


@pytest.mark.parametrize("who", ["sup", "admin"])
def test_supervisor_and_admin_approve(programme, aud, request, who):
    add(programme, aud)
    approve(programme, request.getfixturevalue(who))
    assert fresh(programme).approved_revision == 1


def test_supervisor_without_the_capability_keeps_the_programme(modules_on, sup):
    created = write(sup)
    assert add(created, sup).number == 1


def test_every_change_refused_while_the_module_is_off(programme, aud, sup):
    item = add(programme, aud)
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    with pytest.raises(Http404):
        write(aud)
    with pytest.raises(Http404):
        add(programme, aud)
    with pytest.raises(Http404):
        edit(programme, aud, item, area="Elsewhere")
    with pytest.raises(Http404):
        remove(programme, aud, item)
    with pytest.raises(Http404):
        update(programme, aud, title="Another")
    with pytest.raises(Http404):
        approve(programme, sup)
    assert fresh(item).area == "Receiving"


# ------------------------------------------------------------------------------ stale and input


def test_stale_revision_refused_everywhere(programme, aud, sup):
    item = add(programme, aud)
    old = fresh(programme).revision - 1
    calls = [
        lambda: ps.update_programme(
            actor=aud,
            programme=programme,
            expected_revision=old,
            title="New",
            period_from=START,
            period_to=END,
            approach=APPROACH,
        ),
        lambda: ps.add_item(actor=aud, programme=programme, expected_revision=old, **item_values()),
        lambda: ps.update_item(
            actor=aud,
            programme=programme,
            expected_revision=old,
            item=item,
            **item_values(area="Elsewhere"),
        ),
        lambda: ps.remove_item(
            actor=aud, programme=programme, expected_revision=old, item=item, reason="Gone."
        ),
        lambda: ps.approve(actor=sup, programme=programme, expected_revision=old),
        lambda: ps.approve(actor=sup, programme=programme, expected_revision=None),
    ]
    for call in calls:
        with pytest.raises(ValidationError) as caught:
            call()
        assert ps.STALE in caught.value.messages
    assert fresh(programme).approved_revision == 0 and fresh(item).removed_at is None


def test_programme_details_are_checked(modules_on, aud):
    with pytest.raises(ValidationError):
        write(aud, title="  ")
    with pytest.raises(ValidationError):
        ps.create_programme(actor=aud, title="T", period_from=START, period_to=END, approach=" ")
    with pytest.raises(ValidationError):
        ps.create_programme(
            actor=aud, title="T", period_from=END, period_to=START, approach=APPROACH
        )
    with pytest.raises(ValidationError):
        ps.create_programme(
            actor=aud,
            title="T",
            period_from=date(2027, 1, 1),
            period_to=date(2030, 1, 2),
            approach=APPROACH,
        )
    ok = ps.create_programme(
        actor=aud,
        title="T",
        period_from=date(2027, 1, 1),
        period_to=date(2027, 1, 1) + timedelta(days=1095),  # 1096 days: the limit
        approach=APPROACH,
    )
    assert ok.pk


@pytest.mark.parametrize(
    "changes",
    [
        {"audits_due": 0},
        {"audits_due": 13},
        {"audits_due": "2"},
        {"area": " "},
        {"reason": ""},
        {"factors": ["nonsense"]},
    ],
)
def test_item_values_are_checked(programme, aud, changes):
    with pytest.raises(ValidationError):
        add(programme, aud, **changes)
    assert not ProgrammeItem.objects.exists()


def test_factors_kept_once_in_the_list_order(programme, aud):
    item = add(programme, aud, factors=["complaints", "importance", "complaints"])
    assert fresh(item).factors == ["importance", "complaints"]


def test_items_are_numbered_after_the_last_one(programme, aud):
    first, second = add(programme, aud), add(programme, aud, area="Other")
    remove(programme, aud, second)
    third = add(programme, aud, area="Third")
    assert (first.number, second.number, third.number) == (1, 2, 3)


# ------------------------------------------------------------------------------ reasons


def test_unchanged_saves_are_refused(programme, aud):
    item = add(programme, aud)
    with pytest.raises(ValidationError) as caught:
        update(programme, aud)
    assert ps.UNCHANGED in caught.value.messages
    with pytest.raises(ValidationError) as caught:
        edit(programme, aud, item)
    assert ps.UNCHANGED in caught.value.messages


def test_a_reason_is_needed_for_details_once_approved(approved, aud):
    with pytest.raises(ValidationError) as caught:
        update(approved, aud, title="Programme 2027 (revised)", reason="")
    assert "reason" in caught.value.error_dict
    assert fresh(approved).status == ProgrammeStatus.APPROVED
    update(approved, aud, title="Programme 2027 (revised)", reason="Scope widened.")
    assert fresh(approved).status == ProgrammeStatus.CHANGED


def test_reason_is_needed_for_details_before_approval(programme, aud):
    with pytest.raises(ValidationError) as caught:
        update(programme, aud, title="Programme 2027 (draft)", reason="")
    assert "reason" in caught.value.error_dict
    assert fresh(programme).status == ProgrammeStatus.DRAFT


def test_a_reason_is_needed_to_edit_draft_and_approved_items(programme, aud, sup):
    first = add(programme, aud)
    with pytest.raises(ValidationError) as caught:
        edit(programme, aud, first, area="Receiving bench", change_reason="")
    assert "change_reason" in caught.value.error_dict
    edit(programme, aud, first, area="Receiving bench", change_reason="Clarify location.")
    approve(programme, sup)
    with pytest.raises(ValidationError) as caught:
        edit(programme, aud, first, area="Receiving bench 2", change_reason="")
    assert "change_reason" in caught.value.error_dict
    edit(programme, aud, first, area="Receiving bench 2", change_reason="Renamed on the site plan.")
    added_later = add(programme, aud, area="New area")
    edit(programme, aud, added_later, area="New area 2", change_reason="Clarify location.")
    assert fresh(added_later).area == "New area 2"


def test_removal_needs_a_reason_and_keeps_the_row(programme, aud):
    item = add(programme, aud)
    with pytest.raises(ValidationError):
        remove(programme, aud, item, reason=" ")
    removed = remove(programme, aud, item, reason="Out of scope.")
    stored = fresh(removed)
    assert stored.removed_at and stored.removed_by == aud
    assert stored.removal_reason == "Out of scope."


def test_a_removed_item_is_not_changed_or_removed_again(programme, aud):
    item = add(programme, aud)
    remove(programme, aud, item)
    with pytest.raises(ValidationError) as caught:
        edit(programme, aud, item, area="Elsewhere")
    assert ps.ITEM_GONE in caught.value.messages
    with pytest.raises(ValidationError):
        remove(programme, aud, item)


def test_an_item_of_another_programme_is_not_found(programme, aud):
    other = write(aud)
    item = add(other, aud)
    with pytest.raises(Http404):
        edit(programme, aud, item, area="Elsewhere")
    with pytest.raises(Http404):
        remove(programme, aud, item)


# ------------------------------------------------------------------------------ status cycle


def test_status_cycle_and_approved_in(programme, aud, sup):
    first = add(programme, aud)
    assert fresh(programme).status == ProgrammeStatus.DRAFT and first.approved_in is None
    approve(programme, sup)
    current = fresh(programme)
    assert (current.status, current.approved_revision) == (ProgrammeStatus.APPROVED, 1)
    assert fresh(first).approved_in == 1
    second = add(programme, aud, area="Reporting")
    assert fresh(programme).status == ProgrammeStatus.CHANGED
    assert fresh(second).approved_in is None
    approve(programme, sup)
    assert fresh(programme).status == ProgrammeStatus.APPROVED
    assert fresh(programme).approved_revision == 2
    assert fresh(second).approved_in == 2
    assert fresh(first).approved_in == 1, "A later approval does not move the first one."
    edit(programme, aud, first, area="Receiving bench", change_reason="Renamed.")
    approve(programme, sup)
    assert fresh(first).approved_in == 1 and fresh(second).approved_in == 2
    assert list(ProgrammeApproval.objects.values_list("number", flat=True)) == [1, 2, 3]


@pytest.mark.parametrize(
    "change",
    [
        lambda p, aud, item: update(p, aud, title="Changed", reason="Because."),
        lambda p, aud, item: add(p, aud, area="Another"),
        lambda p, aud, item: edit(p, aud, item, area="Changed", change_reason="Because."),
        lambda p, aud, item: remove(p, aud, add(p, aud, area="Temp")),
    ],
)
def test_any_change_after_approval_marks_it_changed(approved, aud, change):
    item = ProgrammeItem.objects.get(programme=approved, number=1)
    change(approved, aud, item)
    assert fresh(approved).status == ProgrammeStatus.CHANGED


def test_every_change_advances_the_revision(programme, aud):
    start = fresh(programme).revision
    item = add(programme, aud)
    edit(programme, aud, item, area="Elsewhere")
    remove(programme, aud, item)
    assert fresh(programme).revision == start + 3


# ------------------------------------------------------------------------------ approval refusals


def test_approval_refused_when_nothing_changed(approved, sup):
    with pytest.raises(ValidationError) as caught:
        approve(approved, sup)
    assert ps.APPROVED_ALREADY in caught.value.messages
    assert fresh(approved).approved_revision == 1


def test_approval_refused_without_live_items(programme, aud, sup):
    with pytest.raises(ValidationError) as caught:
        approve(programme, sup)
    assert ps.NO_ITEMS in caught.value.messages
    item = add(programme, aud)
    remove(programme, aud, item)
    with pytest.raises(ValidationError) as caught:
        approve(programme, sup)
    assert ps.NO_ITEMS in caught.value.messages
    assert not ProgrammeApproval.objects.exists()


def test_approval_refused_when_the_shown_digest_differs(programme, aud, sup):
    add(programme, aud)
    shown = ps.facts_digest(ps.approval_facts(programme), sup)
    add(programme, aud, area="Added after the page was drawn")
    with pytest.raises(ValidationError) as caught:
        approve(programme, sup, shown_digest=shown)
    assert SIGNED_CHANGED in caught.value.messages
    assert fresh(programme).approved_revision == 0 and not SignOff.objects.exists()


def test_approval_accepts_the_digest_of_what_it_signs(programme, aud, sup):
    add(programme, aud)
    shown = ps.facts_digest(ps.approval_facts(programme), sup)
    approve(programme, sup, shown_digest=shown)
    assert fresh(programme).approved_revision == 1


def test_approval_refused_when_the_password_hash_changed(programme, aud, sup):
    add(programme, aud)
    old = fresh(sup).password
    sup.set_password("another-password-518!")
    sup.save()
    with pytest.raises(ValidationError) as caught:
        approve(programme, sup, password_hash=old)
    assert "confirm_password" in caught.value.error_dict
    assert not SignOff.objects.exists() and fresh(programme).approved_revision == 0


# ------------------------------------------------------------------------------ facts and events


def test_approval_facts_contents(programme, aud, sup):
    first = add(programme, aud, factors=["importance", "complaints"])
    gone = add(programme, aud, area="Dropped area")
    approve(programme, sup)
    remove(programme, aud, gone, reason="Merged into receiving.")
    second = add(programme, aud, area="Reporting", audits_due=1)
    facts = ps.approval_facts(fresh(programme))
    assert facts["revision"] == 2
    assert facts["programme"]["number"] == programme.number
    assert facts["programme"]["period_from"] == "2027-01-01"
    assert [row["id"] for row in facts["items"]] == [first.pk, second.pk]
    assert [row["first_approved_in"] for row in facts["items"]] == [1, 0]
    assert facts["items"][0]["factors"] == ["Importance and risk", "Complaints"]
    assert facts["items"][1]["audits_due"] == 1
    assert [(row["id"], row["reason"]) for row in facts["removed"]] == [
        (gone.pk, "Merged into receiving.")
    ]
    assert facts["removed"][0]["area"] == "Dropped area"


def test_first_revision_facts_mark_every_item_new(programme, aud):
    add(programme, aud)
    add(programme, aud, area="Second")
    facts = ps.approval_facts(programme)
    assert facts["revision"] == 1
    assert {row["first_approved_in"] for row in facts["items"]} == {0}
    assert facts["removed"] == []


def test_the_sign_off_holds_the_facts(approved, sup):
    approval = ProgrammeApproval.objects.get(programme=approved)
    sign_off = SignOff.objects.get(pk=approval.sign_off_id)
    assert (sign_off.record_type, sign_off.record_id) == (ps.SIGNED_RECORD, approved.pk)
    assert sign_off.meaning == "approved" and sign_off.signed_by == sup
    from core import signoffs

    record = signoffs.signed(sign_off)["record"]
    assert record["revision"] == 1 and record["programme"]["id"] == approved.pk


def test_events_are_written_with_coded_payloads(programme, aud, sup):
    assert events(programme, "audit_programme.created").count() == 1
    created = events(programme, "audit_programme.created").get()
    assert created.after["number"] == programme.number and created.actor == aud
    item = add(programme, aud)
    added = events(programme, "audit_programme.item_added").get()
    assert added.after["item_id"] == item.pk and added.after["number"] == 1
    assert added.before == {"status": "draft"} and added.after["status"] == "draft"
    assert added.reason == item.reason
    update(programme, aud, title="Programme 2027 (draft)", reason="Clarify title.")
    changed = events(programme, "audit_programme.updated").get()
    assert changed.before["title"] == "Programme 2027"
    assert changed.after["title"] == "Programme 2027 (draft)"
    approve(programme, sup)
    done = events(programme, "audit_programme.approved").get()
    assert done.actor == sup
    assert done.before == {"status": "draft", "approved_revision": 0}
    assert done.after["status"] == "approved" and done.after["approved_revision"] == 1
    assert done.after["items_first_approved"] == [item.pk]
    assert {"sign_off", "meaning", "checksum"} <= set(done.after)
    edit(programme, aud, item, area="Elsewhere", change_reason="Renamed.")
    edited = events(programme, "audit_programme.item_updated").get()
    assert edited.reason == "Renamed."
    assert edited.before["area"] == "Receiving" and edited.after["status"] == "changed"
    assert edited.before["status"] == "approved"
    remove(programme, aud, item, reason="Out of scope.")
    removed = events(programme, "audit_programme.item_removed").get()
    assert removed.reason == "Out of scope."
    assert removed.after == {"item_id": item.pk, "number": 1, "status": "changed"}


def test_refused_changes_write_no_event(programme, aud, tech):
    before = events(programme).count()
    with pytest.raises(PermissionDenied):
        add(programme, tech)
    with pytest.raises(ValidationError):
        add(programme, aud, audits_due=0)
    assert events(programme).count() == before


def test_item_limit(programme, aud, monkeypatch):
    monkeypatch.setattr(ps, "ITEM_LIMIT", 2)
    add(programme, aud)
    add(programme, aud, area="Second")
    with pytest.raises(ValidationError):
        add(programme, aud, area="Third")
