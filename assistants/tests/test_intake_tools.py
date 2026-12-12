"""From the synthetic approval through a look-up, opening entry and retry."""

import json

import pytest
from django.urls import reverse
from jsonschema import Draft202012Validator

from assistants import authorization, registry
from assistants.models import ActionReceipt, Activity, DeskAction, Disclosure, Group
from assistants.tests.test_action_tools import KEY, call, catalog, connect
from assistants.tests.test_action_tools import enabled as enabled
from assistants.tests.test_authorization import choice as choice
from assistants.tests.test_authorization import exchange, renew
from assistants.tests.test_ticket_tools import ORIGIN
from assistants.tests.test_ticket_tools import desk as desk
from core.models import AccessRecord
from desk.models import EntryKind, ServiceRequest
from request_forms.models import FieldKind, FieldValue, RequestTemplate, TemplateField

pytestmark = pytest.mark.django_db
OPEN = (
    (DeskAction.LOG, "ticket_categories", "staff"),
    (DeskAction.RAISE, "portal_get_service", "portal"),
)


@pytest.fixture
def service(desk):
    form = RequestTemplate.objects.create(
        key="pickup", name="Collect a parcel", featured=True, category=desk.category
    )
    TemplateField.objects.create(
        template=form,
        key="location",
        label="Collection point",
        kind=FieldKind.SHORT_TEXT,
        required=True,
    )
    return form


def read(client, name, **args):
    response = call(client, name, args)["result"]
    assert not response["isError"]
    return response["structuredContent"]


@pytest.mark.parametrize("action,lookup,account", OPEN)
def test_supporting_read_requires_the_action_at_approval_and_at_use(
    desk, choice, enabled, action, lookup, account
):
    actor = getattr(desk, account)
    offer = registry.offer(actor, enabled, choice["client"], requested_actions=[action])
    assert offer.actions == (action,) and lookup not in offer.tools
    request = choice | {"user": actor, "tools": offer.tools, "requested_actions": [action]}
    assert authorization.approve(**(request | {"tools": [*offer.tools, lookup]})) == (None, None)
    grant, code = authorization.approve(**request, approved_actions=[action])
    assert grant.tools == [*offer.tools, action, lookup]
    tokens = exchange(code)
    assert tokens["scope"] == renew(tokens)["scope"] == f"mcp:read mcp:{action}"

    reader = connect(choice, enabled, actor)
    writer = connect(choice, enabled, actor, action)
    assert catalog(writer).keys() - catalog(reader).keys() == {action, lookup}
    assert call(reader, lookup, {})["error"]["code"] == -32602
    # A look-up name alone cannot confer authority even if present in a stored list.
    grant.tools.remove(action)
    with pytest.raises(registry.UnknownTool):
        registry.invoke(grant, enabled, lookup, {})
    for active in (True, False):
        if not active:
            enabled.actions.remove(action)
            enabled.save()
        rows = {row["name"]: row for row in registry.catalog(enabled)}
        assert rows[lookup]["requires_action"] == action
        assert rows[lookup]["enabled"] == rows[action]["enabled"] == active
        assert bool(rows[lookup]["fields"]) == active
    assert catalog(writer).keys() == catalog(reader).keys()
    for name in [lookup, action]:
        assert call(writer, name, {})["error"]["code"] == -32602


def test_directory_and_menu_identifiers_follow_live_approval(desk, choice, enabled, service):
    enabled.groups.append(Group.CLIENTS)
    enabled.save()
    staff = connect(choice, enabled, desk.staff, DeskAction.LOG)
    portal = connect(choice, enabled, desk.portal, DeskAction.RAISE)
    args = {"client_id": desk.client.pk}

    def assert_schemas(available):
        client_schema = catalog(staff)["get_client"]["outputSchema"]["properties"]
        menu_schema = catalog(portal)["portal_service_menu"]["outputSchema"]["properties"]
        assert ("site_id" in client_schema["sites"]["items"]["properties"]) == available
        assert ("service_key" in menu_schema["items"]["items"]["properties"]) == available

    assert_schemas(True)
    assert read(staff, "get_client", **args)["sites"][0]["site_id"] == desk.site.pk
    featured, general = read(portal, "portal_service_menu")["items"]
    assert featured["service_key"] == service.key and "service_key" not in general
    enabled.actions = [DeskAction.REPLY, DeskAction.TAKE]
    enabled.save()
    assert_schemas(False)
    assert "site_id" not in read(staff, "get_client", **args)["sites"][0]
    assert "service_key" not in read(portal, "portal_service_menu")["items"][0]


def log_args(client, desk):
    assert "get_client" not in catalog(client)
    (category,) = read(client, "ticket_categories")["items"]
    return {
        "idempotency_key": KEY,
        "client_id": desk.client.pk,
        "category": category["category"],
        "category_terms": category["category_terms"],
        "channel": "email",
        "subject": "Parcel collection",
        "body": "Check the dispatch schedule.",
    }


def portal_args(client, desk):
    service = read(client, "portal_service_menu")["items"][0]
    form = read(client, "portal_get_service", service_key=service["service_key"])
    return {
        "idempotency_key": KEY,
        "service_key": service["service_key"],
        "expected_definition": form["expected_definition"],
        "answers": {"location": "East entrance"},
        "site_id": desk.site.pk,
    }


@pytest.mark.parametrize("action,lookup,account", OPEN)
def test_open_ticket_and_replay(desk, choice, enabled, service, action, lookup, account):
    actor = getattr(desk, account)
    client = connect(choice, enabled, actor, action)
    tools = catalog(client)
    for name in (action, lookup):
        assert tools[name]["annotations"]["readOnlyHint"] == (name == lookup)
        for schema in ("inputSchema", "outputSchema"):
            Draft202012Validator.check_schema(tools[name][schema])
    tool = tools[action]
    assert tool["annotations"]["idempotentHint"] and not tool["annotations"]["destructiveHint"]
    portal = action == DeskAction.RAISE
    args = (portal_args if portal else log_args)(client, desk)
    Draft202012Validator(tool["inputSchema"]).validate(args)
    result = call(client, action, args)["result"]
    assert not result["isError"]
    ticket = ServiceRequest.objects.get()
    if portal:
        path = reverse("portal:request-detail", args=[ticket.number])
        assert ticket.filled_form.template == service
        assert FieldValue.objects.get().value == args["answers"]["location"]
    else:
        path = reverse("desk:request-detail", args=[ticket.pk])
    data = result["structuredContent"]
    Draft202012Validator(tool["outputSchema"]).validate(data)
    assert (
        data
        == json.loads(result["content"][0]["text"])
        == {
            "number": ticket.number,
            "revision": ticket.revision,
            "url": ORIGIN + path,
        }
    )
    assert call(client, action, dict(reversed(args.items())))["result"] == result
    changed = call(client, action, args | {"subject": "Different"})["result"]
    assert changed["isError"] and "key" in changed["content"][0]["text"]
    assert ServiceRequest.objects.count() == 1
    receipt = ActionReceipt.objects.get()
    assert receipt.ticket == ticket and receipt.operation == action
    assert receipt.entry.kind == (EntryKind.REPLY if portal else EntryKind.NOTE)
    assert receipt.entry.author == ticket.created_by == actor
    assert AccessRecord.objects.filter(ticket_id=ticket.pk).count() == 2
    calls = Activity.objects.filter(operation=action, outcome=Activity.Outcome.ALLOWED)
    assert calls.filter(connection=receipt.connection, classes=[Disclosure.FACTS]).count() == 2


@pytest.mark.parametrize("action,lookup,account", OPEN)
def test_only_declared_intake_inputs_reach_the_handler(
    desk, choice, enabled, service, action, lookup, account
):
    client = connect(choice, enabled, getattr(desk, account), action)
    if action == DeskAction.LOG:
        args = log_args(client, desk)
        invalid = [{"channel": "portal"}, {"client_id": True}, {"body": " "}, {"answers": {}}]
    else:
        args = portal_args(client, desk)
        invalid = [{"client_id": desk.other.pk}, {"answers": []}, {"answers": {"location": 4}}]
    invalid.extend(
        [
            {"priority": "high"},
            {"assignee": desk.staff.pk},
            {"status": "closed"},
            {"site_id": -1},
            {"subject": "A" * 121},
            {"body": "B" * 10001},
            {"idempotency_key": "short"},
        ]
    )
    schema = catalog(client)[action]["inputSchema"]
    for payload in [
        *(args | change for change in invalid),
        *({k: v for k, v in args.items() if k != missing} for missing in schema["required"]),
    ]:
        result = call(client, action, payload)["result"]
        assert result["isError"] and "arguments" in result["content"][0]["text"]
    assert not ServiceRequest.objects.exists() and not ActionReceipt.objects.exists()


def test_form_errors_give_fixed_guidance_without_sending_back_arguments(
    desk, choice, enabled, service
):
    client = connect(choice, enabled, desk.portal, DeskAction.RAISE)
    args = portal_args(client, desk)
    for change, guidance in [
        ({"answers": {"unknown": "East entrance"}}, "answers"),
        ({"expected_definition": "0" * 64}, "changed"),
    ]:
        result = call(client, DeskAction.RAISE, args | change)["result"]
        assert result["isError"] and guidance in result["content"][0]["text"]
        assert not any(value in str(result) for value in [KEY, "unknown", "East entrance"])
    assert not ServiceRequest.objects.exists()
