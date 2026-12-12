"""The change, its attribution and the receipt share the authorized transaction."""

from concurrent.futures import Future, ThreadPoolExecutor

import pytest
from django.db import DatabaseError, IntegrityError, transaction

from assistants import authorization, registry
from assistants.models import ActionReceipt, Activity, DeskAction
from assistants.tests.test_action_tools import BODY, KEY, call, connect, issue
from assistants.tests.test_action_tools import enabled as enabled
from assistants.tests.test_authorization import choice as choice
from assistants.tests.test_ticket_tools import desk as desk
from core.models import AccessRecord, AuditEvent
from taxonomy.models import RequestCategory
from teams.models import TeamMembership
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction

pytestmark = pytest.mark.django_db


def note(ticket):
    return {
        "number": ticket.number,
        "expected_revision": ticket.revision,
        "body": BODY,
        "idempotency_key": KEY,
    }


def test_key_binds_the_connection_operation_and_validated_input(desk, choice, enabled):
    ticket = desk.ticket(1)
    args = note(ticket)
    client = connect(choice, enabled, desk.staff, DeskAction.NOTE, DeskAction.TAKE)
    original = call(client, DeskAction.NOTE, args)["result"]
    assert original["structuredContent"]["revision"] == 2
    for name, changed in [
        (DeskAction.NOTE, args | {"number": desk.ticket(2).number}),
        (DeskAction.NOTE, args | {"expected_revision": 2}),
        (DeskAction.NOTE, args | {"body": BODY + " "}),
        (DeskAction.TAKE, {k: v for k, v in args.items() if k != "body"}),
    ]:
        refusal = call(client, name, changed)["result"]
        assert refusal["isError"] and "key" in refusal["content"][0]["text"]
        assert BODY not in str(refusal) and KEY not in str(refusal)

    other = connect(choice, enabled, desk.staff, DeskAction.NOTE)
    second = call(other, DeskAction.NOTE, args | {"expected_revision": 2})["result"]
    assert second["structuredContent"]["revision"] == 3
    # A retry uses the revision the caller originally received, even after later changes.
    reordered = dict(reversed(args.items())) | {"expected_revision": 1.0}
    assert call(client, DeskAction.NOTE, reordered)["result"] == original
    assert ticket.entries.count() == ActionReceipt.objects.count() == 2
    assert AccessRecord.objects.count() == 3
    saved = str(list(ActionReceipt.objects.values()))
    assert BODY not in saved and KEY not in saved


def test_key_rotation_cannot_repeat_a_change(desk, choice, enabled, settings):
    ticket = desk.ticket(1)
    client = connect(choice, enabled, desk.staff, DeskAction.NOTE)
    args = note(ticket)
    original = call(client, DeskAction.NOTE, args)["result"]
    assert not original["isError"]
    settings.SECRET_KEY_FALLBACKS = [settings.SECRET_KEY]
    settings.SECRET_KEY = "synthetic replacement signing key"
    assert call(client, DeskAction.NOTE, args)["result"] == original
    settings.SECRET_KEY_FALLBACKS = []
    for revision in (1, 2):
        refused = call(client, DeskAction.NOTE, args | {"expected_revision": revision})["result"]
        assert refused["isError"] and "key" in refused["content"][0]["text"]
    assert ActionReceipt.objects.count() == ticket.entries.count() == 1


@pytest.mark.parametrize("name", [DeskAction.NOTE, DeskAction.REPLY])
def test_a_receipt_never_grants_access_to_a_hidden_ticket(desk, choice, enabled, name):
    actor = desk.portal if name == DeskAction.REPLY else desk.staff
    client = connect(choice, enabled, actor, name)
    ticket = desk.ticket(1, created_by=desk.portal, channel="portal")
    args = note(ticket)
    assert not call(client, name, args)["result"]["isError"]
    RequestCategory.objects.filter(pk=ticket.category_id).update(is_restricted=True)
    hidden = call(client, name, args)["result"]
    missing = call(client, name, args | {"number": "REQ-999999", "idempotency_key": KEY + "2"})
    assert hidden["isError"] and hidden == missing["result"]
    assert AccessRecord.objects.count() == ticket.entries.count() == 1


def test_assignment_receipt_is_unique_and_immutable(desk, choice, enabled):
    TeamMembership.objects.create(team=desk.team, user=desk.staff)
    ticket = desk.ticket(1)
    client = connect(choice, enabled, desk.staff, DeskAction.TAKE)
    args = {k: v for k, v in note(ticket).items() if k != "body"}
    assert not call(client, DeskAction.TAKE, args)["result"]["isError"]
    receipt = ActionReceipt.objects.get()
    assert receipt.operation == DeskAction.TAKE and receipt.ticket == ticket
    entry = receipt.entry
    assert entry.event_action == "assigned" and entry.request == ticket
    event = AuditEvent.objects.get(action="request.assigned")
    assert event.after["assistant_connection_id"] == receipt.connection_id
    assert event.request_ref == Activity.objects.get(operation=DeskAction.TAKE).request_ref
    assert entry.author == event.actor == receipt.connection.user == desk.staff

    with pytest.raises(DatabaseError), transaction.atomic():
        ActionReceipt.objects.update(revision=100)
    with pytest.raises(DatabaseError), transaction.atomic():
        ActionReceipt.objects.all().delete()
    with pytest.raises(IntegrityError, match="assistant_action_key"), transaction.atomic():
        receipt.pk = None
        receipt.entry = ticket.entries.create(author=desk.staff, kind="note", body="Different")
        receipt.save(force_insert=True)


@pytest.mark.parametrize("model", [AuditEvent, ActionReceipt, AccessRecord, Activity])
def test_history_failure_rolls_back_the_whole_call(desk, choice, enabled, model, monkeypatch):
    ticket = desk.ticket(1)
    client = connect(choice, enabled, desk.staff, DeskAction.NOTE)
    create = model.objects.create

    def fail(**kwargs):
        create(**kwargs)
        assert ticket.entries.exists()
        raise RuntimeError("History unavailable")

    monkeypatch.setattr(model.objects, "create", fail)
    with pytest.raises(RuntimeError, match="History unavailable"):
        call(client, DeskAction.NOTE, note(ticket))
    ticket.refresh_from_db()
    assert ticket.revision == 1 and not ticket.entries.exists()
    assert not ActionReceipt.objects.exists() and not AccessRecord.objects.exists()
    assert not AuditEvent.objects.filter(action="entry.added").exists()
    assert not Activity.objects.filter(action=Activity.Action.CALL).exists()


@pytest.mark.django_db(transaction=True)
def test_action_requires_the_callers_live_authorization(desk, choice, enabled):
    ticket = desk.ticket(1)
    granted, token = issue(choice, enabled, desk.staff, DeskAction.NOTE)

    def denied(connection):
        result = registry.invoke(connection, enabled, DeskAction.NOTE, note(ticket))
        assert result.outcome == Activity.Outcome.NOT_FOUND

    denied(granted)
    with transaction.atomic():
        expired, _, status = authorization.authorize_call(token)
        assert status == 0
    denied(expired)
    with transaction.atomic():
        with transaction.atomic():
            undone, _, status = authorization.authorize_call(token)
            assert status == 0
            transaction.set_rollback(True)
        denied(undone)
    assert not ticket.entries.exists() and not ActionReceipt.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_overlapping_retries_serialize_at_the_connection(desk, choice, enabled):
    ticket = desk.ticket(1)
    _, token = issue(choice, enabled, desk.staff, DeskAction.NOTE)

    @transaction.atomic
    def submit():
        connection, policy, status = authorization.authorize_call(token)
        assert status == 0
        return registry.invoke(connection, policy, DeskAction.NOTE, note(ticket))

    pid = Future()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first = submit()
            assert first.outcome == Activity.Outcome.ALLOWED
            worker = pool.submit(on_database_connection, pid, submit)
            assert waits_for_this_transaction(pid.result(5), worker)
        assert worker.result(10) == first
    assert ActionReceipt.objects.count() == ticket.entries.count() == 1
    assert AuditEvent.objects.filter(action="entry.added").count() == 1
    assert AccessRecord.objects.count() == 2
