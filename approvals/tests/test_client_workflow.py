"""Client approval across the form, ticket and portal service boundaries."""

# ruff: noqa: F811 - shared request form fixtures
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections, transaction

from approvals import client_workflow as client
from approvals import eligibility, workflow
from approvals.models import End, Outcome, State
from approvals.tests.test_runtime import correct, details, resolve, states, step, threshold, waiting
from clients.models import PortalAccess
from core.models import AuditEvent
from desk import services as desk
from desk.models import ServiceRequest
from request_forms.models import Audience, TemplateField
from request_forms.tests.conftest import (  # noqa: F401
    admin,
    agent,
    catalog,
    clinic,
    colleague,
    group,
    logistics,
    make_user,
    other_org,
    outsider,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_values import current, portal_raise, staff_raise

pytestmark = pytest.mark.django_db

APPROVE = dict(outcome=Outcome.APPROVED, reason="The additional work is authorized.")
EXTERNAL = dict(**APPROVE, received_from="Budget holder", received_via="Phone call")
CHANGE = dict(name="Change of provider", instructions="May we use the alternate provider?")


@pytest.fixture
def reviewer(colleague):
    PortalAccess.objects.filter(user=colleague).update(approve_organization=True)
    return colleague


def test_mixed_plan_blocks_early_and_unqualified_decisions(
    pickup, portal_user, reviewer, outsider, admin
):
    step(pickup, 1, admin)
    step(pickup, 2, client_approval=True, preset=True)
    step(pickup, 3, admin)
    PortalAccess.objects.filter(user__in=[portal_user, outsider]).update(approve_organization=True)
    ticket = portal_raise(portal_user, pickup, {"count": 1})
    queued = ticket.approval_attempts.get(slot__position=2)
    with pytest.raises(ValidationError, match="changed"):
        client.decide(**details(ticket, reviewer, queued), **APPROVE)
    with pytest.raises(PermissionDenied):
        client.decide(**details(ticket, reviewer), **APPROVE)
    ticket = workflow.decide(**details(ticket, admin), outcome="approved")
    assert states(ticket) == ["approved", "waiting", "queued"]
    assert not eligibility.can_decide(admin, waiting(ticket))
    assert not eligibility.can_record_external(admin, waiting(ticket))
    with pytest.raises(PermissionDenied):
        workflow.decide(**details(ticket, admin), **APPROVE)
    with pytest.raises(PermissionDenied):
        client.record_external(**details(ticket, admin), **EXTERNAL)
    with pytest.raises(ServiceRequest.DoesNotExist):
        client.decide(**details(ticket, outsider), **APPROVE)
    with pytest.raises(PermissionDenied):
        client.decide(**details(ticket, portal_user), **APPROVE)
    with pytest.raises(ValidationError, match="changed"):
        client.decide(**details(ticket, reviewer, queued), **APPROVE)
    for outcome in ("changes", "withdrawn", "superseded", ""):
        with pytest.raises(ValidationError, match="outcome"):
            client.decide(**details(ticket, reviewer), outcome=outcome, reason="Other")
    for outcome in ("approved", "declined"):
        with pytest.raises(ValidationError, match="reason"):
            client.decide(**details(ticket, reviewer), outcome=outcome, reason=" ")
    ask = waiting(ticket)
    ticket = client.decide(**details(ticket, reviewer), **APPROVE)
    assert states(ticket) == ["approved", "approved", "waiting"]
    assert ask.end.actor == reviewer and ask.end.reason == APPROVE["reason"]
    assert ask.end.ticket_revision == ticket.revision
    assert ask.end.received_from == ask.end.received_via == ""
    event = AuditEvent.objects.get(actor=reviewer, action="request.approval.decided")
    assert event.after == {"attempt_id": ask.pk, "step_key": "review-2", "outcome": "approved"}


def test_external_requires_evidence_and_no_current_approver(pickup, clinic, agent, reviewer):
    step(pickup, 1, client_approval=True)
    assert not states(staff_raise(agent, pickup, {"count": 1}))
    ticket = staff_raise(agent, pickup, {"count": 1}, client=clinic)
    ask = waiting(ticket)
    PortalAccess.objects.filter(user=reviewer).update(approve_organization=False)
    assert eligibility.can_record_external(agent, ask)
    with pytest.raises(PermissionDenied):
        client.decide(**details(ticket, reviewer), **APPROVE)
    with pytest.raises(PermissionDenied):
        client.record_external(**details(ticket, reviewer), **EXTERNAL)
    for field in ("received_from", "received_via", "reason"):
        with pytest.raises(ValidationError, match=field):
            client.record_external(**details(ticket, agent), **{**EXTERNAL, field: " "})
    with pytest.raises(ValidationError, match="received_from"):
        client.record_external(**details(ticket, agent), **{**EXTERNAL, "received_from": "x" * 161})
    ticket = client.record_external(**details(ticket, agent), **EXTERNAL)
    assert states(ticket) == ["approved"]
    assert ask.end.actor == agent
    assert ask.end.received_from == EXTERNAL["received_from"]
    assert ask.end.received_via == EXTERNAL["received_via"]
    event = ticket.entries.get(event_action="approval.decided")
    assert event.event_data == {"attempt_id": ask.pk, "step_key": "review-1", "outcome": "approved"}


def test_cumulative_margin_pins_approved_answer_and_displaces_later_wait(
    pickup, clinic, agent, admin, reviewer
):
    amount = pickup.fields.get(key="count")
    amount.whole_number = False
    amount.save()
    configured = step(
        pickup,
        1,
        client_approval=True,
        amount_field=amount,
        margin=Decimal("0.1000"),
        conditions=threshold(pickup),
    )
    step(pickup, 2, admin)
    ticket = staff_raise(agent, pickup, {"count": 2}, client=clinic)
    assert states(ticket) == ["skipped", "waiting"]
    correct(ticket, agent, count=3)
    first = waiting(ticket)
    assert first.answer_ids == [current(ticket)["count"].pk]
    before = details(ticket, reviewer)
    correct(ticket, agent, count="3.1")
    with pytest.raises(ValidationError, match="changed"):
        client.decide(**before, **APPROVE)
    approved = current(ticket)["count"]
    ticket = client.decide(**details(ticket, reviewer), **APPROVE)
    assert first.end.answer_ids == [approved.pk]
    later = waiting(ticket)
    configured.margin = Decimal("10")
    configured.save()
    for number in ("2", "3.15", "3.2"):
        correct(ticket, agent, count=number)
        assert waiting(ticket) == later
    correct(ticket, agent, count="3.2001")
    assert later.end.outcome == Outcome.SUPERSEDED
    assert states(ticket) == ["waiting", "queued"]
    assert waiting(ticket).slot == first.slot
    assert first.end.outcome == Outcome.APPROVED
    ticket = client.decide(**details(ticket, reviewer), **APPROVE)
    correct(ticket, agent, count="3.3001")
    assert states(ticket) == ["approved", "waiting"]
    correct(ticket, agent, count="3.3002")
    assert states(ticket) == ["waiting", "queued"]
    with pytest.raises(ValidationError, match="decision"):
        resolve(ticket, agent)


def test_optional_and_zero_margin_across_decline_and_resolution(pickup, agent, clinic, admin):
    amount = pickup.fields.get(key="count")
    step(pickup, 1, client_approval=True, amount_field=amount)
    step(pickup, 2, client_approval=True, amount_field=amount, margin=Decimal("0"))
    step(pickup, 3, admin)
    ticket = staff_raise(agent, pickup, {"count": 3}, client=clinic)
    for _ in range(2):
        ticket = client.record_external(**details(ticket, agent), **EXTERNAL)
    last = waiting(ticket)
    ticket = workflow.decide(**details(ticket, admin), outcome="declined", reason="Check details.")
    correct(ticket, agent, count=4)
    assert states(ticket) == ["approved", "approved", "declined"]
    ticket = workflow.ask_again(**details(ticket, admin, last), reason="Details checked.")
    assert states(ticket) == ["approved", "waiting", "queued"]
    ticket = client.record_external(**details(ticket, agent), **EXTERNAL)
    ticket = workflow.decide(**details(ticket, admin), outcome="approved")
    ticket = resolve(ticket, agent)
    with pytest.raises(ValidationError, match="Reopen"):
        correct(ticket, agent, count=5)
    assert current(ticket)["count"].value == "4"
    correct(ticket, agent, count=2)
    assert states(ticket) == ["approved"] * 3


def test_amount_required_visible_at_capture_and_decision(pickup, clinic, agent, reviewer):
    amount = pickup.fields.get(key="count")
    step(pickup, 1, client_approval=True, amount_field=amount)
    ticket = staff_raise(agent, pickup, {}, client=clinic, details_not_known=True)
    ask = waiting(ticket)
    with pytest.raises(ValidationError, match="amount"):
        client.decide(**details(ticket, reviewer), **APPROVE)
    correct(ticket, agent, count=4)
    assert eligibility.current_amount(ask.slot) == current(ticket)["count"]
    correct(ticket, agent, count=None)
    assert eligibility.current_amount(ask.slot) is None
    correct(ticket, agent, count=5)
    for change in (
        {"audience": Audience.STAFF},
        {"holds_patient_information": True},
        {"is_active": False},
    ):
        TemplateField.objects.filter(pk=amount.pk).update(**change)
        assert eligibility.current_amount(ask.slot) is None
        with pytest.raises(ValidationError, match="amount"):
            client.decide(**details(ticket, reviewer), **APPROVE)
        amount.save()
    TemplateField.objects.filter(pk=amount.pk).update(audience=Audience.STAFF)
    correct(ticket, agent, count=6)
    amount.save()
    assert eligibility.current_amount(ask.slot) is None
    PortalAccess.objects.filter(user=reviewer).update(approve_organization=False)
    assert not eligibility.can_record_external(agent, ask)
    with pytest.raises(ValidationError, match="amount"):
        client.record_external(**details(ticket, agent), **EXTERNAL)
    assert waiting(ticket) == ask and not End.objects.exists()


def test_change_without_form_appends_and_stops_after_decline_or_withdrawal(
    agent, admin, clinic, pickup_category, reviewer
):
    ticket = desk.create_request(
        actor=agent,
        category=pickup_category,
        subject="Courier",
        first_entry_kind="note",
        first_entry_body="Courier requested.",
        channel="phone",
        client=clinic,
    )

    def request(actor, **kwargs):
        return client.request_change(
            actor=actor, ticket=ticket, expected_revision=ticket.revision, **{**CHANGE, **kwargs}
        )

    with pytest.raises(PermissionDenied):
        request(reviewer)
    for invalid in (dict(name=" "), dict(name="x" * 121), dict(instructions="")):
        with pytest.raises(ValidationError):
            request(agent, **invalid)
    before = ticket.revision
    ticket = request(agent)
    first = waiting(ticket)
    assert first.slot.step is None and first.slot.name == CHANGE["name"]
    assert first.ticket_revision == before + 1
    with pytest.raises(ValidationError, match="changed"):
        client.request_change(actor=agent, ticket=ticket, expected_revision=before, **CHANGE)
    ticket = request(agent, name="A second request")
    assert states(ticket) == ["waiting", "queued"]
    assert waiting(ticket) == first
    ticket = client.decide(**details(ticket, reviewer), outcome="declined", reason="Not needed.")
    assert states(ticket) == ["declined", "stopped"]
    with pytest.raises(PermissionDenied):
        request(agent)
    ticket = workflow.ask_again(**details(ticket, admin, first), reason="Please reconsider.")
    ticket = client.decide(**details(ticket, reviewer), **APPROVE)
    assert waiting(ticket).slot.name == "A second request"
    ticket = workflow.withdraw(**details(ticket, admin), reason="No longer needed.")
    with pytest.raises(PermissionDenied):
        request(agent)
    assert ticket.entries.filter(event_action="approval.client_change").count() == 2


@pytest.mark.django_db(transaction=True)
def test_racing_portal_approvers_commit_one_decision(agent, pickup, portal_user, clinic, reviewer):
    step(pickup, 1, client_approval=True)
    PortalAccess.objects.filter(user=portal_user).update(approve_organization=True)
    ticket = staff_raise(agent, pickup, {"count": 3}, client=clinic)
    ask = waiting(ticket)
    barrier = Barrier(2)

    def run(actor):
        try:
            barrier.wait(timeout=10)
            client.decide(**details(ticket, actor, ask), **APPROVE)
            return "approved"
        except ValidationError as exc:
            assert desk.STALE in exc.messages
            return "stale"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, (portal_user, reviewer))) == ["approved", "stale"]
    assert End.objects.filter(attempt=ask).count() == 1
    assert ticket.entries.filter(event_action="approval.decided").count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_field_edit_refuses_decision(agent, pickup, clinic, reviewer):
    amount = pickup.fields.get(key="count")
    step(pickup, 1, client_approval=True, amount_field=amount)
    ticket = staff_raise(agent, pickup, {"count": 3}, client=clinic)

    def decide():
        try:
            client.decide(**details(ticket, reviewer), **APPROVE)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        TemplateField.objects.select_for_update().get(pk=amount.pk)
        with pytest.raises(ValidationError, match="settings"):
            pool.submit(decide).result(timeout=10)
    assert states(ticket) == [State.WAITING]
    assert not End.objects.exists()


def test_replacing_cleared_or_hidden_amount_cannot_inherit_approval(
    pickup, agent, clinic, reviewer
):
    amount = pickup.fields.get(key="count")
    configured = step(pickup, 1, client_approval=True, amount_field=amount, margin=Decimal("1"))
    ticket = staff_raise(agent, pickup, {"count": 3}, client=clinic)
    ticket = client.decide(**details(ticket, reviewer), **APPROVE)
    correct(ticket, agent, count=None)
    correct(ticket, agent, count=4)
    assert states(ticket) == ["approved"]
    correct(ticket, agent, count=None)
    correct(ticket, agent, count=5)
    assert states(ticket) == ["waiting"]
    ticket = client.decide(**details(ticket, reviewer), **APPROVE)
    configured.active = False
    configured.save()
    amount.audience = Audience.STAFF
    amount.save()
    correct(ticket, agent, count=8)
    assert states(ticket) == ["waiting"]
    assert eligibility.current_amount(waiting(ticket).slot) is None
    with pytest.raises(ValidationError, match="amount"):
        client.decide(**details(ticket, reviewer), **APPROVE)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("grant", [True, False])
def test_authority_changes_during_decision_are_rechecked(
    agent, admin, pickup, clinic, colleague, grant
):
    from clients.services import set_portal_access
    from desk.tests.test_assignment_concurrency import _wait_until_blocked

    step(pickup, 1, client_approval=True)
    access = PortalAccess.objects.get(user=colleague)
    access.approve_organization = not grant
    access.save()
    ticket = staff_raise(agent, pickup, {"count": 1}, client=clinic)
    ask = waiting(ticket)

    def decide():
        try:
            if grant:
                client.record_external(**details(ticket, agent, ask), **EXTERNAL)
            else:
                client.decide(**details(ticket, colleague, ask), **APPROVE)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            set_portal_access(
                actor=admin,
                user_id=colleague.pk,
                expected_client_id=clinic.pk,
                expected_revision=access.revision,
                whole_organization=True,
                approve_organization=grant,
                reason="Change of review duties.",
            )
            ServiceRequest.objects.select_for_update().get(pk=ticket.pk)
            result = pool.submit(decide)
            assert _wait_until_blocked()
        with pytest.raises(PermissionDenied):
            result.result(timeout=10)
    assert waiting(ticket) == ask and not End.objects.exists()


def test_temporary_task_access_does_not_allow_client_requests_or_evidence(
    pickup, agent, admin, clinic
):
    from approvals.selectors import work_tickets
    from desk.selectors import staff_requests
    from teams.models import Team, TeamMembership, TeamPolicy
    from ticket_tasks.models import Recipe

    step(pickup, 1, client_approval=True)
    team = Team.objects.create(slug="exchanges", name="Exchanges")
    TeamMembership.objects.create(team=team, user=agent)
    Recipe.objects.create(template=pickup, key="exchange", title="Exchange containers", team=team)
    ticket = staff_raise(admin, pickup, {"count": 2}, client=clinic)
    TeamPolicy.objects.create(is_enabled=True)
    assert not staff_requests(agent).filter(pk=ticket.pk).exists()
    assert work_tickets(agent).filter(pk=ticket.pk).exists()
    assert not eligibility.can_request_change(agent, ticket)
    assert not eligibility.can_record_external(agent, waiting(ticket))
    with pytest.raises(ServiceRequest.DoesNotExist):
        client.request_change(
            actor=agent, ticket=ticket, expected_revision=ticket.revision, **CHANGE
        )
    with pytest.raises(ServiceRequest.DoesNotExist):
        client.record_external(**details(ticket, agent), **EXTERNAL)
    assert states(ticket) == ["waiting"]
    assert not End.objects.exists()


def test_later_condition_uses_last_approval_to_check_increases(pickup, clinic, agent, reviewer):
    amount = pickup.fields.get(key="count")
    handling = pickup.fields.get(key="handling")
    condition = {
        "all": [
            {"field": f"answer.{handling.pk}", "op": "eq", "value": "Frozen", "kind": handling.kind}
        ]
    }
    step(
        pickup,
        1,
        client_approval=True,
        amount_field=amount,
        margin=Decimal("0"),
        conditions=condition,
    )
    ticket = staff_raise(agent, pickup, {"count": 1, "handling": "Frozen"}, client=clinic)
    ticket = client.decide(**details(ticket, reviewer), **APPROVE)
    correct(ticket, agent, handling="Room temperature", count=3)
    assert states(ticket) == ["approved"]
    correct(ticket, agent, handling="Frozen")
    assert states(ticket) == ["waiting"]
