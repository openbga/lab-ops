"""The desk service contract for calls after connection authorization."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from assistants import desk_actions
from assistants.schema import Context, Unavailable
from clients.models import PortalAccess
from core.models import AuditEvent
from desk import services
from desk.models import AuthorCapacity, EntryKind, Status
from desk.portal_scope import portal_requests
from desk.visibility import is_client_visible
from jobs.models import JobSettings
from routing.models import Event
from routing.services import create_rule
from teams.models import TeamPolicy

from .test_contract import new_request, set_status
from .test_entry_author_capacity import raise_in_portal

pytestmark = pytest.mark.django_db


def context(user):
    return Context(user, frozenset(), connection_id=42)


def arguments(ticket):
    return {"number": ticket.number, "expected_revision": ticket.revision}


@pytest.fixture
def portal(clinic_portal, clinic):
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    return clinic_portal


def test_internal_note_on_closed_ticket_keeps_status_and_visibility(agent, category):
    ticket = set_status(new_request(agent, category), Status.CLOSED)
    updated, entry = desk_actions.add_internal_note(
        context(agent), {**arguments(ticket), "body": "  Checked with dispatch.  "}
    )
    assert updated.revision == ticket.revision + 1
    assert updated.status == Status.CLOSED
    assert entry.body == "Checked with dispatch."
    assert entry.author == agent and entry.author_capacity == AuthorCapacity.LABORATORY
    assert entry.kind == EntryKind.NOTE and not is_client_visible(entry)
    event = AuditEvent.objects.get(action="entry.added", object_id=str(entry.pk))
    assert event.actor == agent
    assert event.after == {"assistant_connection_id": 42, "kind": "note"}


@pytest.mark.parametrize("status", [Status.OPEN, Status.WAITING_THIRD_PARTY])
def test_reply_to_own_ticket_keeps_status(portal, category, status):
    ticket = set_status(raise_in_portal(portal, category), status)
    updated, entry = desk_actions.portal_reply(
        context(portal), {**arguments(ticket), "body": "The office opens at nine."}
    )
    assert updated.revision == ticket.revision + 1 and updated.status == status
    assert entry.author == portal and entry.author_capacity == AuthorCapacity.CLIENT
    assert is_client_visible(entry)
    event = AuditEvent.objects.get(action="entry.added", object_id=str(entry.pk))
    assert event.actor == portal
    assert event.after == {"assistant_connection_id": 42, "kind": "reply"}


@pytest.mark.parametrize("status", [Status.WAITING_CLIENT, Status.RESOLVED, Status.CLOSED])
def test_assistant_cannot_reopen_or_reply_after_closure(portal, category, status):
    ticket = set_status(raise_in_portal(portal, category), status)
    with pytest.raises(ValidationError) as error:
        desk_actions.portal_reply(context(portal), {**arguments(ticket), "body": "A reply"})
    ticket.refresh_from_db()
    assert (ticket.status, ticket.revision) == (status, 1)
    assert not ticket.entries.filter(body="A reply").exists()
    if status != Status.CLOSED:
        assert error.value.code == "would_reopen"
        reply = services.add_entry(
            actor=portal, request=ticket, kind=EntryKind.REPLY, body="A reply", expected_revision=1
        )
        assert reply.request.status == Status.OPEN
        event = AuditEvent.objects.get(action="entry.added", object_id=str(reply.pk))
        assert event.after == {"kind": "reply"}


def test_portal_needs_both_ownership_and_current_grant(portal, category, make_user, clinic):
    other = raise_in_portal(make_user("colleague", client=clinic), category)
    own = raise_in_portal(portal, category)
    for ticket in (other, own):
        if ticket == own:
            portal.portal_access.delete()
        assert portal_requests(portal).filter(pk=ticket.pk).exists()
        with pytest.raises(Unavailable):
            desk_actions.portal_reply(context(portal), {**arguments(ticket), "body": "A reply"})
        with pytest.raises(Unavailable):
            desk_actions.locked_ticket(portal, ticket.pk)


def test_account_kind_and_current_staff_role_apply_to_each_action(agent, category, portal):
    ticket = raise_in_portal(portal, category)
    args = {**arguments(ticket), "body": "An update"}
    with pytest.raises(Unavailable):
        desk_actions.add_internal_note(context(portal), args)
    with pytest.raises(Unavailable):
        desk_actions.portal_reply(context(agent), args)
    agent.groups.clear()
    with pytest.raises(Unavailable):
        desk_actions.add_internal_note(context(agent), args)
    assert not ticket.entries.filter(body="An update").exists()


def test_automated_account_with_a_staff_role_cannot_act(agent, category):
    ticket = new_request(agent, category)
    JobSettings.objects.create(system_account=agent)
    with pytest.raises(Unavailable):
        desk_actions.add_internal_note(context(agent), {**arguments(ticket), "body": "A note"})
    with pytest.raises(Unavailable):
        desk_actions.locked_ticket(agent, ticket.pk)


@pytest.mark.parametrize("hidden_after_rule", [True, False])
def test_take_keeps_the_human_assignment_separate_from_a_rule(
    agent, make_user, category, join, quality, hidden_after_rule
):
    ticket = new_request(agent, category)
    join(agent, ticket.team)
    create_rule(
        actor=make_user("dispatcher", "admin"),
        name="Send to review",
        event=Event.ASSIGNED,
        conditions={"all": []},
        team=quality,
        reason="Assignment review",
    )
    if hidden_after_rule:
        TeamPolicy.objects.create(is_enabled=True)
        with pytest.raises(Unavailable):
            desk_actions.take_ticket(context(agent), arguments(ticket))
        ticket.refresh_from_db()
        assert ticket.revision == 1 and ticket.team != quality
        assert not ticket.entries.filter(event_action="assigned").exists()
        return
    updated, entry = desk_actions.take_ticket(context(agent), arguments(ticket))
    assert (updated.team, updated.assignee, updated.revision) == (quality, None, 2)
    assigned, rerouted = ticket.entries.filter(event_action="assigned").order_by("pk")
    assert entry == assigned and entry.author == agent
    assert entry.event_data["assistant_connection_id"] == 42
    assert "assistant_connection_id" not in rerouted.event_data
    event = AuditEvent.objects.get(actor=agent, action="request.assigned", object_id=str(ticket.pk))
    assert event.after == {
        "assistant_connection_id": 42,
        "assignee_id": agent.pk,
        "team_id": ticket.team_id,
    }


def test_take_checks_membership_and_revision_before_assignment(agent, join, category):
    ticket = new_request(agent, category)
    with pytest.raises(ValidationError, match="members"):
        desk_actions.take_ticket(context(agent), arguments(ticket))
    join(agent, ticket.team)
    with pytest.raises(ValidationError) as error:
        desk_actions.take_ticket(context(agent), {**arguments(ticket), "expected_revision": 2})
    assert error.value.code == "stale"
    assert not ticket.entries.filter(event_action="assigned").exists()


@pytest.mark.parametrize(
    "extra",
    [
        {"kind": EntryKind.REPLY},
        {"new_status": Status.WAITING_CLIENT},
        {"mention_ids": (1,)},
        {"work_time": {}},
        {"contact": {}},
    ],
)
def test_service_refuses_other_staff_actions(agent, category, extra):
    ticket = new_request(agent, category)
    with pytest.raises(PermissionDenied):
        services.add_entry(
            actor=agent,
            request=ticket,
            assistant_connection_id=42,
            expected_revision=1,
            body="A note",
            **{"kind": EntryKind.NOTE, **extra},
        )
    assert not ticket.entries.filter(body="A note").exists()


@pytest.mark.parametrize("handler", [desk_actions.add_internal_note, desk_actions.take_ticket])
def test_recheck_restriction_under_lock_before_stale_error(
    agent, category, join, handler, monkeypatch
):
    ticket = new_request(agent, category)
    join(agent, ticket.team)
    original = services._locked_request

    def restrict(*args, **kwargs):
        locked = original(*args, **kwargs)
        category.is_restricted = True
        category.save(update_fields=["is_restricted"])
        return locked

    monkeypatch.setattr(services, "_locked_request", restrict)
    with pytest.raises(Unavailable):
        handler(context(agent), {**arguments(ticket), "body": "A note", "expected_revision": 2})
