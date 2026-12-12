"""A duplicate closes once. Its continuing ticket keeps a separate history."""

from importlib import import_module

import pytest
from django.apps import apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.utils import timezone

from core.models import AuditEvent
from desk import services
from desk.models import EntryKind, ServiceRequest, Status
from jobs.models import JobSettings

from .test_contract import new_request, set_status

pytestmark = pytest.mark.django_db
REASON = "The caller confirmed both messages concern the same delivery."


def mark(actor, source, target, **changes):
    return services.mark_duplicate(
        actor=actor,
        request=source,
        continuing=target,
        **{
            "expected_revision": source.revision,
            "continuing_revision": target.revision,
            "reason": REASON,
            **changes,
        },
    )


@pytest.fixture
def pair(agent, category, clinic):
    target = new_request(agent, category, client=clinic, subject="Delivery time")
    source = new_request(agent, category, client=clinic, subject="Delivery time again")
    return source, target


@pytest.mark.parametrize("old", [Status.OPEN, Status.WAITING_CLIENT, Status.WAITING_THIRD_PARTY])
def test_close_link_and_history_are_one_change_per_ticket(agent, pair, old):
    source, target = pair
    set_status(source, old)
    before = {ticket.pk: list(ticket.entries.values()) for ticket in pair}
    closed = mark(agent, source, target, reason=f"  {REASON}  ")
    assert closed.pk == source.pk and closed.duplicate_of_id == target.pk
    source.refresh_from_db()
    target.refresh_from_db()
    assert source.status == Status.CLOSED
    assert source.resolution_summary == "Closed as a duplicate."
    assert source.resolved_at == source.closed_at and source.closed_at is not None
    assert source.duplicate_of == target
    assert target.status == Status.OPEN and target.resolved_at is None
    assert not target.resolution_summary and target.duplicate_of_id is None

    for ticket, action, data, after in (
        (
            source,
            "status_changed",
            {"old": old, "new": Status.CLOSED, "duplicate": True},
            {"status": Status.CLOSED, "duplicate_of_id": target.pk},
        ),
        (target, "duplicate_linked", {"duplicate_id": source.pk}, {"duplicate_id": source.pk}),
    ):
        assert ticket.revision == 2
        entries = list(ticket.entries.values())
        assert entries[:-1] == before[ticket.pk]
        event = entries[-1]
        assert event["kind"] == EntryKind.EVENT and event["author_id"] == agent.pk
        assert event["event_action"] == action and event["event_data"] == data
        assert event["body"] == ""
        audit = AuditEvent.objects.get(action=f"request.{action}", object_id=str(ticket.pk))
        assert audit.actor == agent and audit.reason == REASON and audit.after == after


def test_keep_original_resolution_and_allow_more_than_one_duplicate(agent, category, clinic, pair):
    first, target = pair
    second = new_request(agent, category, client=clinic)
    for ticket in (first, target):
        services.change_status(
            actor=agent,
            request=ticket,
            expected_revision=ticket.revision,
            status=Status.RESOLVED,
            summary=ticket.subject,
        )
        ticket.refresh_from_db()
    resolved_at = target.resolved_at
    closed = mark(agent, first, target)
    assert closed.resolution_summary == first.subject and closed.resolved_at == first.resolved_at
    target.refresh_from_db()
    mark(agent, second, target)
    target.refresh_from_db()
    assert target.resolution_summary == target.subject and target.resolved_at == resolved_at
    assert target.status == Status.RESOLVED and target.revision == 4
    assert set(target.duplicates.all()) == {first, second}
    # Closing the continuing ticket later must leave the links intact.
    services.change_status(
        actor=agent, request=target, expected_revision=target.revision, status=Status.CLOSED
    )
    services.add_entry(
        actor=agent,
        request=closed,
        expected_revision=closed.revision,
        kind=EntryKind.NOTE,
        body="Dispatch called again.",
    )
    assert set(target.duplicates.all()) == {first, second}


def test_refuse_self_missing_organization_other_client_and_closed(agent, pair, category, water):
    source, target = pair
    anonymous = new_request(agent, category)
    other = new_request(agent, category, client=water)
    closed = set_status(new_request(agent, category, client=source.client), Status.CLOSED)
    for first, second in (
        (source, source),
        (source, anonymous),
        (anonymous, source),
        (anonymous, new_request(agent, category)),
        (source, other),
        (source, closed),
        (closed, target),
    ):
        with pytest.raises(ValidationError) as refusal:
            mark(agent, first, second)
        assert first.number not in str(refusal.value)
        assert second.number not in str(refusal.value)
    assert not ServiceRequest.objects.filter(duplicate_of__isnull=False).exists()


def test_cannot_redirect_a_ticket_with_even_one_hidden_duplicate(
    agent, pair, privacy_category, make_user
):
    target, third = pair
    lead = make_user("lead", "supervisor")
    hidden = new_request(
        lead, privacy_category, client=target.client, subject="Restricted duplicate"
    )
    mark(lead, hidden, target)
    target.refresh_from_db()
    with pytest.raises(ValidationError) as refusal:
        mark(agent, target, third)
    assert hidden.number not in str(refusal.value) and hidden.subject not in str(refusal.value)
    assert "This ticket cannot be marked as a duplicate." in refusal.value.messages
    assert not third.duplicates.exists()


def test_require_reason_and_current_revision_of_both(agent, pair):
    for changes in (
        {"reason": " \n "},
        {"expected_revision": None},
        {"continuing_revision": None},
        {"expected_revision": True},
        {"continuing_revision": 1.5},
        {"expected_revision": 2},
        {"continuing_revision": 2},
    ):
        with pytest.raises(ValidationError) as refusal:
            mark(agent, *pair, **changes)
        assert all(ticket.number not in str(refusal.value) for ticket in pair)
    assert not AuditEvent.objects.filter(action="request.duplicate_linked").exists()
    for ticket in pair:
        ticket.refresh_from_db()
        assert (ticket.status, ticket.revision) == (Status.OPEN, 1)


def test_both_tickets_require_ordinary_staff_scope(agent, pair, privacy_category, clinic_portal):
    source, target = pair
    hidden = new_request(agent, privacy_category, client=target.client, subject="Staff only")
    for actor, first, second in (
        (clinic_portal, source, target),
        (agent, hidden, target),
        (agent, source, hidden),
    ):
        with pytest.raises(PermissionDenied) as refusal:
            mark(actor, first, second)
        assert hidden.number not in str(refusal.value) and hidden.subject not in str(refusal.value)
    assert not ServiceRequest.objects.filter(duplicate_of__isnull=False).exists()


def test_system_account_cannot_mark_duplicates_even_with_a_staff_role(agent, pair):
    JobSettings.objects.create(system_account=agent)
    with pytest.raises(PermissionDenied):
        mark(agent, *pair)


def test_database_guards_identity_client_and_link_history(agent, category, water, pair):
    source, target = pair
    other = new_request(agent, category, client=water)
    third = new_request(agent, category, client=target.client)
    now = timezone.now()
    close = {"status": Status.CLOSED, "resolved_at": now, "closed_at": now}

    def refused(ticket, **updates):
        with pytest.raises(DatabaseError), transaction.atomic():
            ServiceRequest.objects.filter(pk=ticket.pk).update(**updates)

    refused(source, duplicate_of=target)
    refused(source, duplicate_of=source, **close)
    refused(source, duplicate_of=other, **close)
    refused(source, duplicate_of=target, client=None, **close)
    mark(agent, source, target)
    refused(source, duplicate_of=None)
    refused(source, duplicate_of=third)
    refused(source, client=water)
    refused(target, client=water)
    refused(target, duplicate_of=third, **close)
    refused(third, duplicate_of=source, **close)

    migration = import_module("desk.migrations.0015_duplicate_tickets")
    with connection.schema_editor() as editor, pytest.raises(IrreversibleError):
        migration.preserve_links(apps, editor)
