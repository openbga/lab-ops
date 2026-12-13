"""Status is attached to a set of item answers on one ordinary ticket."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor

from approvals import workflow
from approvals.models import Step
from core.models import AuditEvent
from desk import fulfilment, services, timeline
from desk.fulfilment import change_fulfilment, portal_fulfilment, portal_order, staff_fulfilment
from desk.fulfilment_models import FulfilmentLine
from desk.models import FulfilmentChange, ServiceRequest, Status
from jobs.models import Notice
from request_forms.models import Audience, Catalog, FieldKind, RequestTemplate
from request_forms.services import correct_values, update_field
from request_forms.tests.conftest import definition_of
from request_forms.tests.test_values import current, portal_raise, staff_raise
from taxonomy.models import RequestCategory
from teams.models import TeamPolicy

pytestmark = pytest.mark.django_db


@pytest.fixture
def paper(db):
    return Catalog.objects.create(key="office", name="Office supplies").items.create(name="Paper")


@pytest.fixture
def form(group, paper):
    category = RequestCategory.objects.create(
        key="office", name="Office requests", parent=group, client_may_raise=True
    )
    template = RequestTemplate.objects.create(
        key="stationery", name="Stationery", category=category, offered_in_portal=True
    )
    for key, audience in (
        ("items", Audience.CLIENT),
        ("extra", Audience.SHOWN),
        ("internal", Audience.STAFF),
    ):
        template.fields.create(
            key=key,
            label=key.title(),
            kind=FieldKind.ITEMS,
            catalog=paper.catalog,
            audience=audience,
        )
    template.fields.create(key="count", label="Desks", kind=FieldKind.NUMBER)
    return template


@pytest.fixture
def admin(make_user):
    return make_user("office_admin", "admin")


def change(ticket, actor, status, reason="Office update", **kwargs):
    if "order_token" not in kwargs:
        kwargs["order_token"] = staff_fulfilment(actor=actor, request=ticket).token
    return change_fulfilment(
        actor=actor,
        request=ticket,
        expected_revision=ticket.revision,
        status=status,
        reason=reason,
        **kwargs,
    )


def supply(ticket, actor, amount=None, reason="Office update"):
    state = staff_fulfilment(actor=actor, request=ticket)
    quantities = (
        {line.input_name: line.remaining for line in state.lines}
        if amount is None
        else {state.lines[0].input_name: amount}
    )
    return change(ticket, actor, "supply", reason, quantities=quantities, order_token=state.token)


def correct(ticket, actor, **values):
    rows = current(ticket)
    correct_values(
        actor=actor,
        request=ticket,
        expected_definition=definition_of(ticket),
        expected={key: rows[key].pk if key in rows else None for key in values},
        values=values,
        reason="Updated stationery request.",
    )
    ticket.refresh_from_db()


def step(form, position, person, **fields):
    step = Step.objects.create(
        template=form,
        position=position,
        key=f"check-{position}",
        name=f"Check {position}",
        instructions="Review the office request.",
        **fields,
    )
    step.people.add(person)
    return step


def waiting(ticket, actor):
    return dict(
        actor=actor,
        ticket=ticket,
        expected_revision=ticket.revision,
        attempt_id=ticket.approval_states.get(state="waiting").attempt_id,
    )


def test_staff_history_and_portal_status_are_separate_from_ticket_status(
    form, paper, agent, clinic_portal
):
    ticket = portal_raise(clinic_portal, form, {"items": {paper.pk: 2}})
    original_revision = ticket.revision
    notices = Notice.objects.count()
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.status == "requested" and state.can_fill and not state.needs_review
    assert portal_fulfilment(actor=clinic_portal, request=ticket) == "requested"
    assert not FulfilmentChange.objects.exists()

    reason = "Private desk note"
    ticket = supply(ticket, agent, 1, f"  {reason}  ")
    assert ticket.revision == original_revision + 1 and ticket.status == Status.OPEN
    assert portal_fulfilment(actor=clinic_portal, request=ticket).label == "Partly filled"
    entry = ticket.entries.get(event_action="fulfilment_changed")
    change_row = ticket.fulfilment_changes.get()
    assert change_row.ticket_revision == ticket.revision
    assert change_row.actor == agent and change_row.reason == reason
    assert change_row.answer_ids == [current(ticket)["items"].pk]
    assert entry.author == agent and reason not in str(entry.event_data)
    assert entry.event_data == {
        "old": "requested",
        "new": "partly_filled",
        "change_id": change_row.pk,
    }
    assert (
        timeline.describe([entry])[0].phrase == "Fulfilment changed from Requested to Partly filled"
    )
    audit = AuditEvent.objects.get(action="request.fulfilment_changed")
    assert audit.actor == agent and audit.reason == reason and audit.object_id == str(ticket.pk)
    assert timeline.audit_changes([audit], request=None)[0].changes == [
        ("Fulfilment", "Requested", "Partly filled")
    ]
    for status in ("filled", "cancelled", "requested", "in_progress"):
        if status == "filled":
            ticket = supply(ticket, agent)
        elif status == "requested":
            ticket = change(ticket, agent, "correct", quantities={state.lines[0].input_name: 0})
        else:
            ticket = change(ticket, agent, status)
        assert ticket.status == Status.OPEN
        assert portal_fulfilment(actor=clinic_portal, request=ticket) == status
    assert Notice.objects.count() == notices
    assert ticket.fulfilment_changes.count() == 5


def test_missing_hidden_and_cleared_items_do_not_create_orders(form, paper, agent, clinic_portal):
    for values in ({"count": 1}, {"internal": {paper.pk: 1}}):
        ticket = staff_raise(agent, form, values)
        assert staff_fulfilment(actor=agent, request=ticket) is None
        with pytest.raises(ValidationError, match="no order"):
            change(ticket, agent, "filled", order_token="")
    form.fields.filter(key="internal").update(audience=Audience.CLIENT)
    assert staff_fulfilment(actor=agent, request=ticket) is None
    ticket = portal_raise(clinic_portal, form, {"items": {paper.pk: 1}})
    ticket = supply(ticket, agent)
    correct(ticket, agent, items={})
    assert staff_fulfilment(actor=agent, request=ticket) is None
    assert portal_fulfilment(actor=clinic_portal, request=ticket) is None
    correct(ticket, agent, items={paper.pk: 1})
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.status == "requested" and state.needs_review


def test_setup_change_rejects_stale_order_even_with_same_revision(form, paper, agent, admin):
    items = {paper.pk: 1}
    ticket = staff_raise(agent, form, {"items": items, "extra": items, "internal": items})
    ticket = supply(ticket, agent)
    rows = current(ticket)
    assert ticket.fulfilment_changes.get().answer_ids == sorted(
        [rows["items"].pk, rows["extra"].pk]
    )
    previous = staff_fulfilment(actor=agent, request=ticket)
    field = form.fields.get(key="items")
    update_field(
        actor=admin,
        field_id=field.pk,
        expected_revision=field.revision,
        reason="Staff audience",
        audience=Audience.STAFF,
    )
    with pytest.raises(ValidationError, match="changed"):
        change(ticket, agent, "cancelled", order_token=previous.token)
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.status == "requested" and state.needs_review
    ticket = change(ticket, agent, "cancelled", reviewed=True)
    assert ticket.fulfilment_changes.get(status="cancelled").answer_ids == [rows["extra"].pk]
    form.fields.filter(key="extra").update(holds_patient_information=True)
    assert staff_fulfilment(actor=agent, request=ticket) is None


def test_every_non_skipped_step_must_cover_each_answer(form, paper, agent, admin):
    step(form, 1, admin)
    step(form, 2, admin)
    items = {paper.pk: 2}
    ticket = staff_raise(agent, form, {"items": items, "extra": items})
    ticket = change(ticket, agent, "in_progress")
    assert not staff_fulfilment(actor=agent, request=ticket).can_fill
    with pytest.raises(ValidationError, match="approval"):
        supply(ticket, agent, 1)
    ticket = workflow.decide(
        **waiting(ticket, admin), outcome="changes", reason="Paper size noted."
    )
    with pytest.raises(ValidationError, match="approval"):
        supply(ticket, agent)
    ticket = workflow.decide(**waiting(ticket, admin), outcome="approved")
    ticket = supply(ticket, agent, 1)
    assert ticket.fulfilment_changes.get(status="partly_filled").approval_end_ids == list(
        ticket.approval_states.order_by("slot__position").values_list("attempt__end__pk", flat=True)
    )
    correct(ticket, agent, count=2)
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.status == "partly_filled" and state.can_fill
    different = paper.catalog.items.create(name="Envelopes")
    correct(ticket, agent, extra={different.pk: 2})
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.status == "requested" and not state.can_fill and state.needs_review
    assert dict(state.choices) == {"cancelled": "Cancelled"}
    with pytest.raises(ValidationError, match="approval"):
        supply(ticket, agent)
    assert ticket.fulfilment_changes.count() == 2


def test_all_skipped_allows_fill_and_keeps_pinned_evaluation(form, paper, agent, admin):
    number = form.fields.get(key="count")
    conditions = {
        "all": [{"field": f"answer.{number.pk}", "op": "gte", "value": "3", "kind": number.kind}]
    }
    step(form, 1, admin, conditions=conditions)
    ticket = staff_raise(agent, form, {"items": {paper.pk: 1}, "count": 1})
    step(form, 2, admin)
    ticket = supply(ticket, agent)
    assert ticket.fulfilment_changes.get().skipped_attempt_ids == [
        ticket.approval_states.get(state="skipped").attempt_id
    ]


@pytest.mark.parametrize("outcome", ["declined", "withdrawn"])
def test_stopped_plans_block_filling(form, paper, agent, admin, outcome):
    step(form, 1, admin)
    step(form, 2, admin)
    ticket = staff_raise(agent, form, {"items": {paper.pk: 1}})
    if outcome == "withdrawn":
        ticket = workflow.withdraw(**waiting(ticket, admin), reason="Closed office")
    else:
        ticket = workflow.decide(**waiting(ticket, admin), outcome=outcome, reason="Closed office")
    with pytest.raises(ValidationError, match="approval"):
        supply(ticket, agent)
    assert change(ticket, agent, "cancelled").status == Status.OPEN


def test_one_off_client_decision_is_also_required(form, paper, agent, admin, clinic, clinic_portal):
    from approvals import client_workflow
    from clients.models import PortalAccess

    PortalAccess.objects.create(
        user=clinic_portal, client=clinic, whole_organization=True, approve_organization=True
    )
    ticket = staff_raise(agent, form, {"items": {paper.pk: 1}}, client=clinic)
    ticket = client_workflow.request_change(
        actor=admin,
        ticket=ticket,
        expected_revision=ticket.revision,
        name="Extra paper",
        instructions="Check the paper count.",
    )
    with pytest.raises(ValidationError, match="approval"):
        supply(ticket, agent)
    ticket = client_workflow.decide(
        **waiting(ticket, clinic_portal), outcome="approved", reason="Confirmed."
    )
    ticket = supply(ticket, agent)
    assert ticket.fulfilment_changes.get().approval_end_ids == [
        ticket.approval_attempts.get().end.pk
    ]


def test_staff_and_portal_scope_are_checked_again(
    form, paper, agent, clinic_portal, make_user, water
):
    ticket = portal_raise(clinic_portal, form, {"items": {paper.pk: 1}})
    token = staff_fulfilment(actor=agent, request=ticket).token
    outsider = make_user("outsider", client=water)
    assert portal_fulfilment(actor=outsider, request=ticket) is None
    assert portal_fulfilment(actor=agent, request=ticket) is None
    with pytest.raises(PermissionDenied):
        change(ticket, clinic_portal, "in_progress", order_token=token)
    TeamPolicy.objects.create(is_enabled=True)
    assert staff_fulfilment(actor=agent, request=ticket) is None
    with pytest.raises(ServiceRequest.DoesNotExist):
        change(ticket, agent, "in_progress", order_token=token)
    assert not FulfilmentChange.objects.exists()


def test_validates_reason_transition_and_closed_ticket(form, paper, agent):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 1}})
    for status in ("requested", "complete", ""):
        with pytest.raises(ValidationError, match="different"):
            change(ticket, agent, status)
    for reason in ("  ", None, "Office\x00notes"):
        with pytest.raises(ValidationError, match="reason"):
            change(ticket, agent, "filled", reason)
    with pytest.raises(ValidationError, match="changed"):
        change_fulfilment(
            actor=agent,
            request=ticket,
            expected_revision=float(ticket.revision),
            order_token=staff_fulfilment(actor=agent, request=ticket).token,
            status="filled",
            reason="Paper received",
        )
    ticket = services.change_status(
        actor=agent,
        request=ticket,
        expected_revision=ticket.revision,
        status=Status.RESOLVED,
        summary="Recorded order.",
    )
    ticket = change(ticket, agent, "cancelled")
    assert ticket.status == Status.RESOLVED
    ticket = services.change_status(
        actor=agent, request=ticket, expected_revision=ticket.revision, status=Status.CLOSED
    )
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.status == "cancelled" and not state.can_edit
    with pytest.raises(ValidationError, match="closed"):
        change(ticket, agent, "requested")
    assert ticket.fulfilment_changes.count() == 1


def test_failed_audit_rolls_back_every_write(form, paper, agent, monkeypatch):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 1}})

    def fail(**kwargs):
        raise RuntimeError("Audit failure")

    monkeypatch.setattr(fulfilment, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit failure"):
        supply(ticket, agent)
    assert not ticket.entries.filter(event_action="fulfilment_changed").exists()
    assert not ticket.fulfilment_changes.exists()
    assert not FulfilmentLine.objects.exists()
    assert ServiceRequest.objects.get(pk=ticket.pk).revision == ticket.revision


def legacy_decision(ticket, agent, status):
    return ticket.fulfilment_changes.create(
        ticket_revision=ticket.revision,
        actor=agent,
        status=status,
        reason="Earlier order.",
        answer_ids=[current(ticket)["items"].pk],
        approval_end_ids=[],
        skipped_attempt_ids=[],
    )


def test_append_only_in_postgresql_and_irreversible_after_use(form, paper, agent):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 1}})
    legacy_decision(ticket, agent, "in_progress")
    assert not FulfilmentLine.objects.exists()
    with pytest.raises(DatabaseError, match="Historical records cannot be"), transaction.atomic():
        FulfilmentChange.objects.update(status="cancelled")
    with pytest.raises(DatabaseError, match="Historical records cannot be"), transaction.atomic():
        FulfilmentChange.objects.all().delete()
    with pytest.raises(IrreversibleError, match="fulfilment history exists"), transaction.atomic():
        MigrationExecutor(connection).migrate([("desk", "0015_duplicate_tickets")])
    assert FulfilmentChange.objects.get().status == "in_progress"


def test_line_history_is_immutable_and_prevents_reversing_its_migration(form, paper, agent):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 2}})
    supply(ticket, agent, 1)
    with pytest.raises(DatabaseError, match="Historical records cannot be"), transaction.atomic():
        FulfilmentLine.objects.update(supplied=2)
    with pytest.raises(DatabaseError, match="Historical records cannot be"), transaction.atomic():
        FulfilmentLine.objects.all().delete()
    with (
        pytest.raises(IrreversibleError, match="includes supplied quantities"),
        transaction.atomic(),
    ):
        MigrationExecutor(connection).migrate([("desk", "0016_fulfilment")])
    assert FulfilmentLine.objects.get().supplied == 1


@pytest.mark.django_db(transaction=True)
def test_simultaneous_actions_advance_ticket_once(form, paper, agent):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 1}})
    state = staff_fulfilment(actor=agent, request=ticket)
    barrier = Barrier(2)

    def attempt(status):
        try:
            barrier.wait(timeout=10)
            amounts = {state.lines[0].input_name: 1} if status == "supply" else {}
            change(ticket, agent, status, order_token=state.token, quantities=amounts)
            return "saved"
        except ValidationError as error:
            return error.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = pool.map(attempt, ("supply", "cancelled"))
    assert sorted(results) == ["saved", "stale"]
    assert ServiceRequest.objects.get(pk=ticket.pk).revision == ticket.revision + 1
    assert ticket.fulfilment_changes.count() == 1
    assert ticket.entries.filter(event_action="fulfilment_changed").count() == 1
    assert AuditEvent.objects.filter(action="request.fulfilment_changed").count() == 1


def test_status_needs_no_answer_decryption_and_honors_both_patient_flags(
    settings, monkeypatch, form, paper, agent, clinic_portal
):
    from core import protection

    settings.DATA_ENCRYPTION_KEYS = {"test": b"a" * 32}
    values = {"items": {paper.pk: 2}}
    ordinary = portal_raise(clinic_portal, form, values)
    ticket = supply(ordinary, agent)
    form.fields.filter(key="items").update(holds_patient_information=True)
    marked = portal_raise(clinic_portal, form, values)

    def no_reveal(*args, **kwargs):
        pytest.fail("Status should only read answer IDs")

    monkeypatch.setattr(protection, "reveal", no_reveal)
    assert portal_fulfilment(actor=clinic_portal, request=ordinary) is None
    # Simulate an older definition whose current flag differs from the snapshot.
    form.fields.filter(key="items").update(holds_patient_information=False)
    assert staff_fulfilment(actor=agent, request=marked) is None
    assert portal_fulfilment(actor=clinic_portal, request=marked) is None
    assert portal_fulfilment(actor=clinic_portal, request=ticket) == "filled"


def test_recategorization_and_retirement_preserve_existing_order(form, paper, agent, group):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 2}})
    ticket = supply(ticket, agent, 1)
    other = RequestCategory.objects.create(parent=group, key="general", name="General")
    ticket = services.update_properties(
        actor=agent,
        request=ticket,
        expected_revision=ticket.revision,
        priority=ticket.priority,
        category=other,
    )
    form.fields.filter(key="items").update(is_active=False)
    paper.catalog.items.update(is_active=False)
    assert staff_fulfilment(actor=agent, request=ticket).status == "partly_filled"
    supply(ticket, agent)


def test_partial_supply_exact_balances_and_attributed_correction(
    form, paper, agent, admin, clinic_portal
):
    boxes = paper.catalog.items.create(name="Storage boxes", unit="box")
    labels = paper.catalog.items.create(name="Parcel labels", unit="roll")
    ticket = portal_raise(clinic_portal, form, {"items": {boxes.pk: 10, labels.pk: 4}})
    state = staff_fulfilment(actor=agent, request=ticket)
    fields = {line.item_id: line.input_name for line in state.lines}
    for forced in ("partly_filled", "filled"):
        with pytest.raises(ValidationError, match="different"):
            change(ticket, agent, forced)
    ticket = change(
        ticket, agent, "supply", quantities={fields[boxes.pk]: Decimal(6), fields[labels.pk]: 4}
    )
    order = portal_order(actor=clinic_portal, request=ticket)
    assert order.status.label == "Partly filled"
    assert {line.unit: (line.requested, line.supplied, line.remaining) for line in order.lines} == {
        "box": (10, 6, 4),
        "roll": (4, 4, 0),
    }
    assert all(type(line.supplied) is Decimal for line in order.lines)
    assert not hasattr(order, "token") and not hasattr(order, "removed")
    assert portal_order(actor=admin, request=ticket) is None
    with pytest.raises(ValidationError, match="Only 4 remaining"):
        change(ticket, agent, "supply", quantities={fields[boxes.pk]: 5})
    with pytest.raises(ValidationError, match="Only 0 remaining"):
        change(ticket, agent, "supply", quantities={fields[boxes.pk]: 2, fields[labels.pk]: 1})
    assert ticket.fulfilment_changes.count() == 1
    ticket = change(ticket, agent, "supply", quantities={fields[boxes.pk]: 4})
    assert portal_order(actor=clinic_portal, request=ticket).status == "filled"
    with pytest.raises(ValidationError, match="reason"):
        change(ticket, admin, "correct", " ", quantities={fields[boxes.pk]: 9})
    ticket = change(
        ticket, admin, "correct", "One box was counted twice.", quantities={fields[boxes.pk]: 9}
    )
    assert portal_order(actor=clinic_portal, request=ticket).status == "partly_filled"
    history = FulfilmentLine.objects.filter(item=boxes).order_by("change__ticket_revision")
    assert list(history.values_list("previous", "supplied")) == [(0, 6), (6, 10), (10, 9)]
    last = history.last()
    assert last.action == "correct" and last.change.actor == admin and last.change.created_at
    audit = AuditEvent.objects.get(action="request.fulfilment_changed", actor=admin)
    assert audit.after["change_id"] == last.change_id
    assert audit.reason == last.change.reason == "One box was counted twice."
    assert boxes.name not in str(audit.after)


def test_changed_order_requires_review_and_new_approval(form, paper, admin, agent):
    step(form, 1, admin)
    ticket = staff_raise(agent, form, {"items": {paper.pk: 10}})
    ticket = workflow.decide(**waiting(ticket, admin), outcome="approved")
    ticket = supply(ticket, agent, 6)
    original = ticket.fulfilment_changes.get()
    correct(ticket, agent, items={paper.pk: 12})
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.status == "requested" and state.needs_review and not state.can_fill
    assert state.lines[0].supplied == 6 and state.lines[0].remaining == 6
    quantities = {state.lines[0].input_name: 6}
    for action in ("correct", "supply", "review"):
        with pytest.raises(ValidationError, match="approval"):
            change(ticket, agent, action, quantities=quantities, reviewed=True)
    ticket = workflow.ask_again(
        actor=admin,
        ticket=ticket,
        expected_revision=ticket.revision,
        attempt_id=ticket.approval_states.get().attempt_id,
        reason="Check revised amounts.",
    )
    ticket = workflow.decide(**waiting(ticket, admin), outcome="approved")
    with pytest.raises(ValidationError, match="earlier supplies"):
        change(ticket, agent, "supply", quantities=quantities)
    ticket = change(ticket, agent, "supply", quantities=quantities, reviewed=True)
    updated = ticket.fulfilment_changes.get(status="filled")
    assert updated.approval_end_ids != original.approval_end_ids
    assert updated.answer_ids == [current(ticket)["items"].pk] != original.answer_ids
    assert updated.lines.get().previous == 6 and updated.lines.get().supplied == 12
    assert not staff_fulfilment(actor=agent, request=ticket).needs_review


def test_removed_and_reinstated_lines_are_checked_independently(form, paper, agent):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 10}, "extra": {paper.pk: 4}})
    ticket = supply(ticket, agent, 6)
    correct(ticket, agent, items={})
    state = staff_fulfilment(actor=agent, request=ticket)
    assert [line.supplied for line in state.removed] == [6]
    assert [line.supplied for line in state.lines] == [0]
    with pytest.raises(ValidationError, match="earlier supplies"):
        supply(ticket, agent, 1)
    ticket = change(ticket, agent, "review", reviewed=True)
    correct(ticket, agent, items={paper.pk: 5})
    state = staff_fulfilment(actor=agent, request=ticket)
    line = next(line for line in state.lines if line.requested == 5)
    assert line.supplied == 6 and line.remaining == 0
    ticket = change(
        ticket,
        agent,
        "correct",
        "One counted twice.",
        quantities={line.input_name: 5},
        reviewed=True,
    )
    assert staff_fulfilment(actor=agent, request=ticket).status == "partly_filled"
    paper.unit = "carton"
    paper.save()
    correct(ticket, agent, items={paper.pk: 3})
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.removed[0].supplied == 5 and state.removed[0].unit == ""
    assert next(line for line in state.lines if line.unit == "carton").supplied == 0


def test_reduced_order_keeps_actual_supplies_while_filling_other_lines(
    form, paper, agent, admin, clinic_portal
):
    boxes = paper.catalog.items.create(name="Boxes", unit="box")
    rolls = paper.catalog.items.create(name="Parcel labels", unit="roll")
    step(form, 1, admin)
    ticket = portal_raise(clinic_portal, form, {"items": {boxes.pk: 10, rolls.pk: 4}})
    ticket = workflow.decide(**waiting(ticket, admin), outcome="approved")
    ticket = supply(ticket, agent, 6)
    correct(ticket, agent, items={boxes.pk: 5, rolls.pk: 4})
    ticket = workflow.ask_again(
        actor=admin,
        ticket=ticket,
        expected_revision=ticket.revision,
        attempt_id=ticket.approval_states.get().attempt_id,
        reason="Confirm the revised order.",
    )
    ticket = workflow.decide(**waiting(ticket, admin), outcome="approved")
    state = staff_fulfilment(actor=agent, request=ticket)
    box, roll = state.lines
    assert box.item_id == boxes.pk and box.supplied == 6 and box.excess == 1
    assert roll.item_id == rolls.pk and roll.remaining == 4
    with pytest.raises(ValidationError, match="earlier supplies"):
        change(ticket, agent, "review")
    ticket = change(ticket, agent, "review", reviewed=True)
    assert portal_fulfilment(actor=clinic_portal, request=ticket) == "partly_filled"
    with pytest.raises(ValidationError, match="Only 0 remaining"):
        change(ticket, agent, "supply", quantities={box.input_name: 1, roll.input_name: 4})
    with pytest.raises(ValidationError, match="from 0 to 6"):
        change(ticket, agent, "correct", quantities={box.input_name: 7})
    ticket = change(ticket, agent, "supply", quantities={roll.input_name: 4})
    order = portal_order(actor=clinic_portal, request=ticket)
    assert order.status == "filled"
    assert [(line.requested, line.supplied, line.remaining) for line in order.lines] == [
        (5, 6, 0),
        (4, 4, 0),
    ]
    assert list(
        FulfilmentLine.objects.filter(item=boxes)
        .order_by("change__ticket_revision")
        .values_list("supplied", flat=True)
    ) == [6, 6, 6]


def test_legacy_status_keeps_unknown_balances_until_staff_record_each_total(
    form, paper, agent, clinic_portal
):
    labels = paper.catalog.items.create(name="Labels")
    ticket = portal_raise(clinic_portal, form, {"items": {paper.pk: 10, labels.pk: 4}})
    old = legacy_decision(ticket, agent, "partly_filled")
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.status == "partly_filled" and state.legacy
    assert "supply" not in dict(state.choices)
    assert all(
        line.supplied is None and line.remaining is None
        for line in portal_order(actor=clinic_portal, request=ticket).lines
    )
    with pytest.raises(ValidationError, match="different"):
        supply(ticket, agent, 2)
    with pytest.raises(ValidationError, match="confirmed total"):
        change(ticket, agent, "correct", quantities={state.lines[0].input_name: 1})
    ticket = change(
        ticket, agent, "correct", quantities={line.input_name: 1 for line in state.lines}
    )
    assert not old.lines.exists()
    assert ticket.fulfilment_changes.count() == 2
    assert all(row.previous is None for row in FulfilmentLine.objects.all())
    assert all(
        line.supplied == 1 for line in portal_order(actor=clinic_portal, request=ticket).lines
    )


@pytest.mark.parametrize(
    "invalid", [-1, 0, 2.0, True, Decimal("0.2"), Decimal("NaN"), Decimal("Infinity"), "1"]
)
def test_rejects_non_whole_or_empty_issues(form, paper, agent, invalid):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 4}})
    with pytest.raises(ValidationError):
        supply(ticket, agent, invalid)
    assert not FulfilmentLine.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_two_issues_from_the_same_reading_only_supply_once(form, paper, agent, admin):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 10}})
    order = staff_fulfilment(actor=agent, request=ticket)
    barrier = Barrier(2)

    def attempt(actor):
        try:
            barrier.wait(timeout=10)
            change(
                ticket,
                actor,
                "supply",
                quantities={order.lines[0].input_name: 6},
                order_token=order.token,
            )
            return "saved"
        except ValidationError as error:
            return error.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = pool.map(attempt, (agent, admin))
    assert sorted(results) == ["saved", "stale"]
    assert FulfilmentLine.objects.get().supplied == 6
    assert AuditEvent.objects.filter(action="request.fulfilment_changed").count() == 1


def test_cleared_item_list_also_needs_current_approval(form, paper, agent, admin):
    step(form, 1, admin)
    ticket = staff_raise(agent, form, {"items": {paper.pk: 10}, "extra": {paper.pk: 4}})
    ticket = workflow.decide(**waiting(ticket, admin), outcome="approved")
    ticket = supply(ticket, agent, 6)
    correct(ticket, agent, items={})
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.needs_review and not state.can_fill
    with pytest.raises(ValidationError, match="approval"):
        change(ticket, agent, "supply", reviewed=True, quantities={state.lines[0].input_name: 2})
    ticket = workflow.ask_again(
        actor=admin,
        ticket=ticket,
        expected_revision=ticket.revision,
        attempt_id=ticket.approval_states.get().attempt_id,
        reason="Review removal.",
    )
    ticket = workflow.decide(**waiting(ticket, admin), outcome="approved")
    assert staff_fulfilment(actor=agent, request=ticket).can_fill


def test_setup_change_hides_removed_supplies_and_invalidates_review(form, paper, agent):
    ticket = staff_raise(agent, form, {"items": {paper.pk: 10}, "extra": {paper.pk: 4}})
    ticket = supply(ticket, agent, 6)
    correct(ticket, agent, items={})
    state = staff_fulfilment(actor=agent, request=ticket)
    assert state.removed[0].supplied == 6
    form.fields.filter(key="items").update(holds_patient_information=True)
    refreshed = staff_fulfilment(actor=agent, request=ticket)
    assert not refreshed.removed and refreshed.lines == state.lines
    with pytest.raises(ValidationError, match="changed"):
        change(ticket, agent, "review", order_token=state.token, reviewed=True)
