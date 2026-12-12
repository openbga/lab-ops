"""Regression checks for synthetic programme limits, row identity and attributable history."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from internal_audits import programme_services as ps
from internal_audits import services
from internal_audits.models import AuditCoverage, Programme, ProgrammeApproval, ProgrammeItem
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.test_programme_services import (
    START,
    add,
    approve,
    edit,
    events,
    remove,
    update,
    write,
)
from locations.models import PerformingLaboratory

pytestmark = pytest.mark.django_db


@pytest.fixture
def draft(modules_on, sup):
    return write(sup)


@pytest.fixture
def approved_item(draft, sup):
    item = add(draft, sup)
    approve(draft, sup)
    return fresh(item)


def rows(row):
    return type(row).objects.filter(pk=row.pk)


def assert_refused(row, **fields):
    with pytest.raises(DatabaseError), transaction.atomic():
        assert rows(row).update(**fields) == 1


def test_a_programmes_creation_event_stays_with_its_record(draft):
    created = events(draft, "audit_programme.created").get()
    try:
        with transaction.atomic():
            rows(draft).update(id=draft.pk + 1000)
    except DatabaseError:
        pass
    record = Programme.objects.filter(pk=created.object_id, number=created.after["number"])
    assert record.exists(), "The creation event no longer identifies its programme"


def test_an_approved_items_stored_id_still_identifies_the_item(approved_item):
    approval = ProgrammeApproval.objects.get(programme_id=approved_item.programme_id)
    record = signoffs.signed(SignOff.objects.get(pk=approval.sign_off_id))["record"]
    (signed_item,) = record["items"]
    try:
        with transaction.atomic():
            rows(approved_item).update(id=approved_item.pk + 1000)
    except DatabaseError:
        pass
    item = ProgrammeItem.objects.filter(
        id=signed_item["id"], programme_id=record["programme"]["id"], number=signed_item["number"]
    )
    assert item.exists(), "The approved revision's item ID no longer identifies its item"


def test_draft_and_live_item_creation_metadata_stays_fixed(draft, sup, aud):
    item = add(draft, sup)
    other = write(aud)
    for field, value in {
        "number": "PRG-987654",
        "created_at": draft.created_at + timedelta(days=1),
        "created_by_id": aud.pk,
    }.items():
        assert_refused(draft, **{field: value})
    for field, value in {
        "programme_id": other.pk,
        "number": 5,
        "added_at": item.added_at + timedelta(days=1),
        "added_by_id": aud.pk,
    }.items():
        assert_refused(item, **{field: value})


def test_approved_revision_counter_and_item_first_approval(draft, approved_item, sup):
    other = add(draft, sup)
    approve(draft, sup)
    assert fresh(draft).approved_revision == 2
    for item, first in [(approved_item, 1), (other, 2)]:
        assert fresh(item).approved_in == first
        assert_refused(item, approved_in=None)
        assert_refused(item, approved_in=first + 1)
    assert_refused(draft, approved_revision=1)
    assert_refused(draft, approved_revision=0, status="draft")
    assert_refused(draft, approved_revision=2, status="draft")


def test_every_column_of_a_removed_item_stays_fixed(draft, approved_item, sup, aud):
    other = write(aud)
    laboratory = PerformingLaboratory.objects.create(code="SYN", name="Example laboratory")
    removed = remove(draft, sup, approved_item)
    changes = {
        "id": removed.pk + 1000,
        "programme_id": other.pk,
        "laboratory_id": laboratory.pk,
        "number": 7,
        "area": "Retitled",
        "processes": "Other process",
        "requirements": "Other requirements",
        "audits_due": 6,
        "factors": ["changes"],
        "reason": "Different reason.",
        "added_at": removed.added_at + timedelta(days=1),
        "approved_in": 7,
        "removed_at": removed.removed_at + timedelta(days=1),
        "removal_reason": "Another removal reason.",
        "added_by_id": aud.pk,
        "removed_by_id": aud.pk,
    }
    assert set(changes) == {field.attname for field in removed._meta.concrete_fields}
    for field, value in changes.items():
        assert_refused(removed, **{field: value})


def test_every_column_of_an_approval_stays_fixed(draft, approved_item, sup):
    approval = ProgrammeApproval.objects.get(programme=draft)
    other = write(sup)
    changes = {
        "id": approval.pk + 1000,
        "programme_id": other.pk,
        "number": 2,
        "sign_off_id": approval.sign_off_id + 1000,
    }
    assert set(changes) == {field.attname for field in approval._meta.concrete_fields}
    for field, value in changes.items():
        assert_refused(approval, **{field: value})


def test_coverage_rows_keep_every_field_through_a_single_removal(
    draft, approved_item, sup, aud, make_audit
):
    other = add(draft, sup)
    approve(draft, sup)
    audit = make_audit(items=[approved_item])
    row = AuditCoverage.objects.get(audit=audit)
    removal = {"removed_at": timezone.now(), "removed_by_id": aud.pk}
    fixed = {
        "id": row.pk + 1000,
        "added_at": row.added_at + timedelta(days=1),
        "added_by_id": aud.pk,
        "audit_id": make_audit().pk,
        "item_id": other.pk,
    }
    assert set(fixed) | set(removal) == {field.attname for field in row._meta.concrete_fields}
    for field, value in fixed.items():
        assert_refused(row, **removal, **{field: value})
    assert_refused(row, removed_at=removal["removed_at"])
    assert_refused(row, removed_by_id=removal["removed_by_id"])

    assert rows(row).update(**removal) == 1
    assert_refused(row, removed_at=None, removed_by_id=None)
    assert_refused(row, removed_by_id=sup.pk)
    assert_refused(row, removed_at=removal["removed_at"] + timedelta(hours=1))
    assert rows(row).values(*removal).get() == removal
    # Once the first row is off the plan, the same item can be selected on a new row.
    again = AuditCoverage.objects.create(audit=audit, item=approved_item, added_by=sup)
    assert again.pk != row.pk and rows(row).exists()


def test_report_and_acknowledgement_keep_plan_rows(draft, approved_item, sup, manager, make_audit):
    another = add(draft, sup)
    approve(draft, sup)
    audit = make_audit(items=[approved_item])
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    reported = prepare_and_sign(sup, audit, summary="Synthetic report.")
    row = reported.coverage.get()
    for status in ("reported", "closed"):
        if status == "closed":
            go(services.acknowledge, manager, audit, reason="I have reviewed the approved report.")
        assert fresh(audit).status == status
        with pytest.raises(DatabaseError), transaction.atomic():
            AuditCoverage.objects.create(audit=audit, item=another, added_by=sup)
        assert_refused(row, removed_at=timezone.now(), removed_by_id=sup.pk)
    assert fresh(row).removed_at is None
    assert list(audit.coverage.values_list("item_id", flat=True)) == [approved_item.pk]


def test_raw_delete_preserves_all_programme_history(draft, approved_item, sup, make_audit):
    audit = make_audit(items=[approved_item])
    approval = draft.approvals.get()
    row = audit.coverage.get()
    remove(draft, sup, approved_item)
    for obj in [row, approval, approved_item, draft]:
        table = connection.ops.quote_name(obj._meta.db_table)
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {table} WHERE id = %s", [obj.pk])
        assert rows(obj).exists()


def test_direct_plan_insert_requires_an_approved_live_item(draft, sup, make_audit):
    item = add(draft, sup)
    audit = make_audit()
    for state in ("waiting", "approved", "removed"):
        if state == "approved":
            approve(draft, sup)
            AuditCoverage.objects.create(audit=audit, item=item, added_by=sup)
        else:
            if state == "removed":
                remove(draft, sup, item)
            with pytest.raises(DatabaseError), transaction.atomic():
                AuditCoverage.objects.create(audit=make_audit(), item=item, added_by=sup)
    assert list(AuditCoverage.objects.values_list("audit_id", flat=True)) == [audit.pk]


def test_service_text_bounds_count_and_preserve_characters(draft, sup):
    for field, limit in {"title": 160, "approach": 4000}.items():
        with pytest.raises(ValidationError) as rejected:
            write(sup, **{field: "é" * (limit + 1)})
        assert field in rejected.value.error_dict
        created = write(sup, **{field: "é" * limit})
        assert getattr(fresh(created), field) == "é" * limit

    for field, limit in {
        "area": 80,
        "processes": 1000,
        "requirements": 2000,
        "reason": 1000,
    }.items():
        with pytest.raises(ValidationError) as rejected:
            add(draft, sup, **{field: "é" * (limit + 1)})
        assert field in rejected.value.error_dict
        saved = add(draft, sup, **{field: "é" * limit})
        assert getattr(fresh(saved), field) == "é" * limit


def test_a_documented_removal_reason_is_valid_on_the_stored_item(draft, sup):
    item = add(draft, sup)
    reason = "r" * 4000
    removed = remove(draft, sup, item, reason=reason)
    assert events(draft, "audit_programme.item_removed").get().reason == reason
    assert fresh(removed).removal_reason == reason
    # The field as exposed to Django integrations accepts the same record as the operator form.
    fresh(removed).full_clean()


def test_change_reasons_and_frequency_have_inclusive_limits(draft, approved_item, sup):
    approved = approved_item
    reason = "a" * 4000
    for field, action in [
        ("reason", lambda value: update(draft, sup, title="New title", reason=value)),
        (
            "change_reason",
            lambda value: edit(draft, sup, approved, area="New area", change_reason=value),
        ),
        ("reason", lambda value: remove(draft, sup, approved, reason=value)),
    ]:
        with pytest.raises(ValidationError) as rejected:
            action(reason + "a")
        assert field in rejected.value.error_dict
        action(reason)
    assert events(draft).filter(reason=reason).count() == 3
    for due in [0, 13]:
        with pytest.raises(ValidationError) as rejected:
            add(draft, sup, audits_due=due)
        assert "audits_due" in rejected.value.error_dict
    for due in [1, 12]:
        item = add(draft, sup, audits_due=due)
        assert fresh(item).audits_due == due
        assert_refused(item, audits_due=0)
        assert_refused(item, audits_due=13)


def test_the_service_accepts_one_to_1096_days_inclusive(modules_on, sup):
    for days in (1, 1096):
        end = START + timedelta(days=days - 1)
        programme = write(sup, period_to=end)
        assert fresh(programme).period_to == end
    for days in (0, 1097):
        with pytest.raises(ValidationError) as rejected:
            write(sup, period_to=START + timedelta(days=days - 1))
        assert "period_to" in rejected.value.error_dict


def test_removed_items_release_a_place_and_keep_their_numbers(draft, sup):
    first = add(draft, sup)
    for number in range(2, 101):
        assert add(draft, sup).number == number
    full_revision = fresh(draft).revision
    with pytest.raises(ValidationError, match="at most 100"):
        add(draft, sup)
    assert fresh(draft).revision == full_revision
    remove(draft, sup, first)
    assert add(draft, sup).number == 101
    assert draft.items.count() == 101
    assert ps.live_items(draft).count() == 100


@pytest.mark.parametrize("action", ["create", "edit", "add", "edit-item", "remove", "approve"])
def test_event_failure_rolls_back_the_whole_programme_change(draft, sup, monkeypatch, action):
    item = add(draft, sup)
    calls = {
        "create": lambda: write(sup),
        "edit": lambda: update(draft, sup, title="Corrected"),
        "add": lambda: add(draft, sup),
        "edit-item": lambda: edit(draft, sup, item, area="Updated"),
        "remove": lambda: remove(draft, sup, item),
        "approve": lambda: approve(draft, sup),
    }
    stored = (Programme, ProgrammeItem, ProgrammeApproval, SignOff, AuditEvent)

    def snapshot():
        return [list(model.objects.order_by("pk").values()) for model in stored]

    before = snapshot()

    def fail(**kwargs):
        raise RuntimeError("Event store unavailable")

    monkeypatch.setattr(ps, "record_event", fail)
    with pytest.raises(RuntimeError, match="Event store unavailable"):
        calls[action]()
    assert snapshot() == before
