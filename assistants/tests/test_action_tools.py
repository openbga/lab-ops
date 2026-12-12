"""One synthetic connection from approval through ticket detail, change and retry."""

import json

import pytest
from django.test import Client
from jsonschema import Draft202012Validator

from assistants import authorization, registry
from assistants.models import ActionReceipt, Activity, DeskAction, Disclosure, Policy
from assistants.tests.test_authorization import choice as choice
from assistants.tests.test_authorization import exchange
from assistants.tests.test_ticket_tools import desk as desk
from assistants.tests.test_transport import ACCEPT, _modern
from core.models import AccessRecord, AuditEvent
from desk.models import Status
from teams.models import TeamMembership

pytestmark = pytest.mark.django_db
KEY = "example.1234:_-56789"
BODY = "The parcel has arrived."


@pytest.fixture
def enabled(choice):
    policy = Policy.objects.get()
    policy.roles = ["supervisor"]
    policy.allow_portal = True
    policy.actions = DeskAction.values
    policy.save()
    return policy


def issue(choice, policy, user, *actions):
    offered = registry.offer(user, policy, choice["client"], requested_actions=DeskAction.values)
    connection, code = authorization.approve(
        **(choice | {"user": user, "tools": offered.tools}),
        requested_actions=DeskAction.values,
        approved_actions=actions,
    )
    assert connection
    return connection, exchange(code)["access_token"]


def connect(choice, policy, user, *actions):
    _, token = issue(choice, policy, user, *actions)
    return Client(
        enforce_csrf_checks=True,
        headers={"Accept": ACCEPT, "Authorization": f"Bearer {token}"},
    )


def catalog(client):
    tools = _modern(client, "tools/list").json()["result"]["tools"]
    return {tool["name"]: tool for tool in tools}


def call(client, name, args):
    return _modern(
        client,
        "tools/call",
        params={"name": name, "arguments": args},
        headers={"Mcp-Name": name},
    ).json()


def test_actions_need_a_request_and_separate_approval(desk, choice, enabled):
    client = choice["client"]
    for user, expected in [
        (desk.staff, (DeskAction.NOTE, DeskAction.TAKE, DeskAction.LOG)),
        (desk.portal, (DeskAction.REPLY, DeskAction.RAISE)),
    ]:
        reads = registry.offer(user, enabled, client)
        assert not reads.actions and not set(reads.tools).intersection(DeskAction.values)
        offer = registry.offer(user, enabled, client, requested_actions=DeskAction.values)
        assert offer.actions == expected
        assert offer.tools == reads.tools and offer.descriptions == reads.descriptions
        one = registry.offer(user, enabled, client, requested_actions=expected[:1])
        assert one.actions == expected[:1]
    reader = connect(choice, enabled, desk.staff)
    writer = connect(choice, enabled, desk.staff, DeskAction.NOTE)
    assert catalog(writer).keys() - catalog(reader).keys() == {DeskAction.NOTE}
    assert call(reader, DeskAction.NOTE, {})["error"]["code"] == -32602
    assert call(writer, DeskAction.TAKE, {})["error"]["code"] == -32602
    assert call(writer, DeskAction.REPLY, {})["error"]["code"] == -32602
    enabled.allow_portal = False
    assert not registry.offer(
        desk.portal, enabled, client, requested_actions=DeskAction.values
    ).actions
    enabled.actions = [DeskAction.TAKE]
    enabled.save()
    assert not set(catalog(writer)).intersection(DeskAction.values)
    assert call(writer, DeskAction.NOTE, {})["error"]["code"] == -32602
    rows = [row for row in registry.catalog(enabled) if row["action"] and row["enabled"]]
    assert [row["name"] for row in rows] == [DeskAction.TAKE]
    enabled.groups = []
    assert not any(row["action"] and row["enabled"] for row in registry.catalog(enabled))
    assert not registry.offer(
        desk.staff, enabled, client, requested_actions=DeskAction.values
    ).actions


@pytest.mark.parametrize("name", [DeskAction.NOTE, DeskAction.TAKE, DeskAction.REPLY])
def test_change_matches_its_schema_and_returns_only_facts(desk, choice, enabled, name, caplog):
    TeamMembership.objects.create(team=desk.team, user=desk.staff)
    ticket = desk.ticket(1, channel="portal", created_by=desk.portal)
    portal = name == DeskAction.REPLY
    actor = desk.portal if portal else desk.staff
    client = connect(choice, enabled, actor, name)
    tool = catalog(client)[name]
    assert tool["annotations"] == {
        "readOnlyHint": False,
        "openWorldHint": False,
        "idempotentHint": True,
        "destructiveHint": name == DeskAction.TAKE,
    }
    for schema in ("inputSchema", "outputSchema"):
        Draft202012Validator.check_schema(tool[schema])
    read = "portal_get_ticket" if portal else "get_ticket"
    before = call(client, read, {"number": ticket.number})["result"]["structuredContent"]
    args = {
        "number": before["number"],
        "expected_revision": before["revision"],
        "idempotency_key": KEY,
    }
    if name != DeskAction.TAKE:
        args["body"] = BODY
    assert set(tool["inputSchema"]["required"]) == args.keys()
    Draft202012Validator(tool["inputSchema"]).validate(args)
    result = call(client, name, args)["result"]
    assert not result["isError"]
    ticket.refresh_from_db()
    assert ticket.revision > before["revision"]
    data = result["structuredContent"]
    Draft202012Validator(tool["outputSchema"]).validate(data)
    assert (
        json.loads(result["content"][0]["text"])
        == data
        == {
            "url": before["url"],
            "number": ticket.number,
            "revision": ticket.revision,
        }
    )
    assert call(client, name, args)["result"] == result
    receipt = ActionReceipt.objects.get()
    assert receipt.entry.author == actor
    if name == DeskAction.TAKE:
        assert ticket.assignee == actor
    else:
        assert receipt.entry.body == BODY
    calls = Activity.objects.filter(operation=name)
    assert calls.count() == 2
    for event in calls:
        assert event.connection == receipt.connection and event.account == actor
        assert event.classes == [Disclosure.FACTS] and event.outcome == Activity.Outcome.ALLOWED
        access = AccessRecord.objects.get(request_ref=event.request_ref)
        assert (
            access.ticket_id == ticket.pk and access.assistant_connection_id == event.connection_id
        )
    history = str(list(calls.values())) + str(list(AuditEvent.objects.values()))
    assert all(value not in history + str(result) + caplog.text for value in (BODY, KEY))


def test_invalid_action_inputs_refused_before_dispatch(desk, choice, enabled):
    ticket = desk.ticket(1)
    client = connect(choice, enabled, desk.staff, DeskAction.NOTE, DeskAction.TAKE)
    args = dict(number=ticket.number, expected_revision=1, idempotency_key=KEY, body=BODY)
    invalid = [
        *(args | {"number": value} for value in ("REQ-1", "req-000001", "REQ-000001\n")),
        *(args | {"body": value} for value in ("", " \t", "x" * 10001)),
        *(args | {"expected_revision": value} for value in (True, 0, "1", 1.5, 2147483648)),
        *(
            args | {"idempotency_key": value}
            for value in ("x" * 15, "x" * 129, KEY + "\n", KEY + "é")
        ),
        *(args | {field: BODY} for field in ("assignee", "status", "patient_key", "kind")),
        *({k: v for k, v in args.items() if k != missing} for missing in args),
    ]
    for payload in invalid:
        result = call(client, DeskAction.NOTE, payload)["result"]
        assert result["isError"] and "arguments" in result["content"][0]["text"]
        assert KEY not in str(result) and BODY not in str(result)
    assert call(client, DeskAction.TAKE, args)["result"]["isError"]
    assert not ticket.entries.exists() and not ActionReceipt.objects.exists()
    assert not AccessRecord.objects.exists()


def test_portal_refusals_give_only_scoped_guidance(desk, choice, enabled):
    client = connect(choice, enabled, desk.portal, DeskAction.REPLY)
    shared = desk.ticket(1)
    own = desk.ticket(2, channel="portal", created_by=desk.portal)
    waiting = desk.ticket(3, channel="portal", created_by=desk.portal, status=Status.WAITING_CLIENT)

    def reply(number, **changes):
        args = dict(number=number, expected_revision=1, idempotency_key=KEY, body=BODY)
        result = call(client, DeskAction.REPLY, args | changes)["result"]
        assert KEY not in str(result) and BODY not in str(result)
        return result

    missing = reply("REQ-999999")
    assert missing["isError"] and missing == reply(shared.number)
    assert "reopen" in reply(waiting.number)["content"][0]["text"]
    assert "changed" in reply(own.number, expected_revision=2)["content"][0]["text"]
    assert not reply(own.number)["isError"]
    assert "key" in reply(own.number, body="Different")["content"][0]["text"]
    assert ActionReceipt.objects.count() == 1 and AccessRecord.objects.count() == 1
