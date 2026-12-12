"""What a synthetic approved connection can read, and what the laboratory records."""

import json
from datetime import timedelta

import pytest
from django.utils import timezone
from jsonschema import Draft202012Validator

from assistants import authorization, patient, registry
from assistants.clients import Resolved
from assistants.models import (
    OPTIONAL_CLASSES,
    Activity,
    Client,
    Connection,
    Disclosure,
    Group,
    Policy,
)
from assistants.schema import Field, Result
from assistants.tests.test_patient import ANSWER, FORM_EVENT, LINK_EVENT, PERSON_KEY
from assistants.tests.test_patient import case as case
from assistants.tests.test_quality_tools import account
from assistants.tests.test_ticket_tools import desk as desk
from attachments.inspection import inspect_bytes
from clients.models import Client as Organization
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent, Lab, LabModule
from documents import reading
from documents.sample import text_pdf
from documents.tests.conftest import grant
from documents.tests.test_reviews import in_effect, new_document
from internal_audits.models import Audit
from nonconformance.models import Capa, CapaAction, CorrectiveAction, Nonconformance
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db


@pytest.fixture
def policy():
    return Policy.objects.create(
        changed_by=account("administrator", "admin"),
        is_enabled=True,
        roles=["supervisor"],
        allow_portal=True,
        groups=Group.values,
        classes=list(OPTIONAL_CLASSES),
    )


@pytest.fixture
def connect(policy):
    app = Client.objects.create(
        changed_by=policy.changed_by,
        client_id="reader",
        name="Synthetic reader",
        redirect_uris=["https://reader.example/return"],
        allow_patient=True,
        agreement="Agreement recorded for this reader.",
        agreed_by=policy.changed_by,
        agreed_at=timezone.now(),
    )
    client = Resolved(app.client_id, app.name, tuple(app.redirect_uris), app.pk)

    def approve(user, *, patient=False):
        offer = registry.offer(user, policy, client)
        assert not patient or offer.patient
        assert Disclosure.PATIENT not in offer.classes
        return Connection.objects.create(
            user=user,
            client_id=client.client_id,
            client_name=client.name,
            registration=app,
            redirect_uri=client.redirect_uris[0],
            resource="https://lab.example/mcp",
            tools=offer.tools,
            classes=offer.classes,
            patient=patient,
            expires_at=timezone.now() + timedelta(days=1),
        )

    return approve


def listed(connection, policy):
    return {tool["name"]: tool for tool in registry.list_tools(connection, policy)}


def quality_examples(desk):
    staff = desk.staff
    today = timezone.localdate()
    nc = Nonconformance.objects.create(
        number="NC-001",
        title="Filing",
        description="Index",
        severity="minor",
        source="internal",
        raised_by=staff,
    )
    action = CorrectiveAction.objects.create(
        nonconformance=nc,
        assignee=staff,
        created_by=staff,
        description="Check",
        due_on=today,
    )
    capa = Capa.objects.create(
        number="CAPA-001",
        title="Filing",
        problem="Index",
        origin="preventive",
        raised_by=staff,
    )
    plan = CapaAction.objects.create(
        capa=capa,
        kind="preventive",
        owner=staff,
        created_by=staff,
        description="Check",
        due_on=today,
        done_when="Filed",
    )
    audit = Audit.objects.create(
        number="AUD-001",
        title="Office",
        areas="Office",
        criteria="Policy",
        team=desk.team,
        manager=staff,
        created_by=staff,
        planned_from=today,
        planned_to=today,
    )
    document = new_document(staff, desk.team, "DOC-001")
    approver = grant(account("approver"), "approve_procedures")
    in_effect(staff, approver, document, inspect_bytes("index.pdf", text_pdf(["Index"])))
    document.refresh_from_db()
    reading.assign(
        actor=staff,
        document=document,
        expected_revision=document.revision,
        person=staff,
        reason="The staff member maintains this document index.",
    )
    return {
        "get_nonconformance": {"number": nc.number},
        "get_nonconformance_action": {"id": action.pk},
        "get_capa": {"number": capa.number},
        "get_capa_action": {"id": plan.pk},
        "get_internal_audit": {"number": audit.number},
        "get_document": {"number": document.number},
    }


def test_each_advertised_schema_matches_a_real_read(desk, case, policy, connect):
    for key in (Group.NONCONFORMANCE, Group.DOCUMENTS, Group.AUDITS):
        LabModule.objects.create(key=key, is_enabled=True, revision=1)
    ticket = desk.ticket(1)
    case.answer()
    arguments = {
        **quality_examples(desk),
        "get_client": {"client_id": desk.client.pk},
        "get_ticket": {"number": ticket.number},
        "portal_get_ticket": {"number": ticket.number},
        "patient_value": {"number": case.ticket.number, "kind": "answer", "key": "reference"},
    }
    covered = set()
    for reader in (connect(desk.staff), connect(desk.portal), connect(case.staff, patient=True)):
        for name, tool in listed(reader, policy).items():
            if name in covered:
                continue
            assert tool["annotations"]["readOnlyHint"]
            for schema in ("inputSchema", "outputSchema"):
                Draft202012Validator.check_schema(tool[schema])
            args = arguments.get(name, {})
            Draft202012Validator(tool["inputSchema"]).validate(args)
            call = registry.invoke(reader, policy, name, args)
            assert call.outcome == Activity.Outcome.ALLOWED, name
            data = call.result["structuredContent"]
            Draft202012Validator(tool["outputSchema"]).validate(data)
            assert json.loads(call.result["content"][0]["text"]) == data
            if "items" in data:
                assert call.row_count == len(data["items"]) > 0
                assert all(row["url"].startswith("https://lab.example/") for row in data["items"])
            elif name != "whoami":
                assert call.object_id and call.object_type
                assert data["url"].startswith("https://lab.example/")
            covered.add(name)
    assert covered == {
        tool.name for tool in registry.TOOLS if not tool.action and not tool.requires_action
    }
    assert covered == {row["name"] for row in registry.catalog(policy) if row["enabled"]}


def test_identity_and_ticket_opens_follow_the_account(desk, policy, connect):
    Lab.objects.create(name="Example Laboratory")
    ticket = desk.ticket(1)
    restricted = desk.ticket(2, category=desk.restricted)
    for user, capacity, operation, identity in (
        (
            desk.staff,
            AccessCapacity.LABORATORY,
            "get_ticket",
            {"name": "Jo Example", "roles": ["Supervisor"]},
        ),
        (
            desk.portal,
            AccessCapacity.CLIENT,
            "portal_get_ticket",
            {"name": "portal", "roles": [], "organization": desk.client.name},
        ),
    ):
        reader = connect(user)
        tools = listed(reader, policy)
        assert registry.invoke(reader, policy, "whoami", {}).result["structuredContent"] == {
            **identity,
            "laboratory": "Example Laboratory",
            "tools": list(tools),
        }
        if user == desk.portal:
            assert set(tools) == {
                "whoami",
                "portal_get_ticket",
                "portal_search_tickets",
                "portal_service_menu",
            }
            with pytest.raises(registry.UnknownTool):
                registry.invoke(reader, policy, "get_ticket", {"number": ticket.number})
        else:
            assert not any(name.startswith("portal_") for name in tools)
        call = registry.invoke(reader, policy, operation, {"number": ticket.number})
        assert call.object_id == str(ticket.pk) and call.object_type == ticket._meta.label_lower
        opened = AccessRecord.objects.get(assistant_connection_id=reader.pk)
        assert opened.account == user and opened.capacity == capacity
        assert opened.ticket_id == ticket.pk and opened.kind == AccessKind.TICKET
        hidden = registry.invoke(reader, policy, operation, {"number": restricted.number})
        missing = registry.invoke(reader, policy, operation, {"number": "REQ-999999"})
        assert hidden == missing and hidden.outcome == Activity.Outcome.NOT_FOUND
    assert AccessRecord.objects.count() == 2


def test_policy_additions_need_new_consent_and_removals_apply_immediately(desk, policy, connect):
    policy.groups = [Group.CLIENTS, Group.DOCUMENTS]
    policy.classes = [Disclosure.TEXT]
    old = connect(desk.staff)
    policy.groups.append(Group.TICKETS)
    policy.classes.extend([Disclosure.CONTACTS, Disclosure.LINKS])
    switch = LabModule.objects.create(key=Group.DOCUMENTS, is_enabled=True, revision=1)
    new = connect(desk.staff)
    assert set(listed(old, policy)) == {"whoami", "get_client", "search_clients"}
    assert {"get_ticket", "list_to_read"} <= listed(new, policy).keys()
    with pytest.raises(registry.UnknownTool):
        registry.invoke(old, policy, "get_ticket", {})
    switch.is_enabled = False
    switch.save()
    policy.classes.remove(Disclosure.TEXT)
    assert "list_to_read" not in listed(new, policy)
    with pytest.raises(registry.UnknownTool):
        registry.invoke(new, policy, "list_to_read", {})
    for reader, expected in [(old, {"facts"}), (new, {"facts", "contacts", "links"})]:
        schema = listed(reader, policy)["get_client"]["outputSchema"]
        args = {"client_id": desk.client.pk}
        call = registry.invoke(reader, policy, "get_client", args)
        assert set(call.classes) == expected
        result = call.result["structuredContent"]
        assert ("links" in result) == ("links" in expected)
        assert ("links" in schema["properties"]) == ("links" in expected)
        site = result["sites"][0]
        fields = schema["properties"]["sites"]["items"]["properties"]
        for keys in (site, fields):
            assert "instructions" not in keys
            assert ("phone" in keys) == ("contacts" in expected)
        assert desk.site.instructions not in str(call.result)
    row = next(r for r in registry.catalog(policy) if r["name"] == "get_client")
    assert "Sites · Phone" in row["fields"] and "Sites · Internal instructions" not in row["fields"]


def test_list_bounds_and_integer_arguments(desk, policy, connect):
    reader = connect(desk.staff)
    Organization.objects.bulk_create(
        [Organization(name=f"Annex {n:02}", account_number=f"O{n}") for n in range(51)]
    )
    for args in ({"limit": 51}, {"limit": True}, {"offset": 0.1}, {"unknown": "unlisted"}):
        call = registry.invoke(reader, policy, "search_clients", args)
        assert call.outcome == Activity.Outcome.INVALID
        assert call.result["isError"] and "structuredContent" not in call.result
    args = {"query": "Annex", "offset": 0.0, "limit": 50.0}
    first = registry.invoke(reader, policy, "search_clients", args)
    assert first.row_count == first.result["structuredContent"]["next_offset"] == 50
    last = registry.invoke(reader, policy, "search_clients", {**args, "offset": 50.0})
    assert last.row_count == 1 and last.result["structuredContent"]["next_offset"] is None
    assert not AccessRecord.objects.exists()


def test_reject_unclassified_undeclared_and_malformed_fields():
    with pytest.raises(ValueError):
        Field("Unclassified", "")
    with pytest.raises(ValueError):
        Field("Sites", "facts", "object", children={"name": None})
    tool = next(t for t in registry.TOOLS if t.name == "get_client")
    for row in (
        {"unknown": 1},
        {"sites": [{"unknown": 1}]},
        {"sites": [{"active": "yes"}]},
        {"sites": [{}] * 51},
    ):
        with pytest.raises(ValueError):
            tool.project(Result(row), {"facts"})
    site = {"name": "Office", "phone": "555-1111", "instructions": "Details"}
    data, sent = tool.project(Result({"sites": [site]}), {"facts"})
    assert data == {"sites": [{"name": "Office"}]} and sent == ("facts",)


def test_patient_access_needs_consent_and_current_authority(desk, case, policy, connect):
    args = {"kind": "answer", "key": "reference", "number": case.ticket.number}
    case.answer()
    case.attach()
    reader = connect(case.staff, patient=True)
    assert "patient_value" in listed(reader, policy)
    ordinary = registry.invoke(reader, policy, "get_ticket", {"number": case.ticket.number})
    assert ordinary.outcome == Activity.Outcome.ALLOWED and "patient" not in ordinary.classes
    assert all(text not in str(ordinary.result) for text in (ANSWER, PERSON_KEY, "Masked"))

    def unavailable(connection):
        assert "patient_value" not in listed(connection, policy)
        with pytest.raises(registry.UnknownTool):
            registry.invoke(connection, policy, "patient_value", args)

    unavailable(connect(case.staff))
    unavailable(connect(desk.portal))
    case.staff.user_permissions.remove(case.grant)
    unavailable(reader)
    case.staff.user_permissions.add(case.grant)
    Client.objects.filter(pk=reader.registration_id).update(allow_patient=False)
    unavailable(reader)
    assert AccessRecord.objects.get().kind == AccessKind.TICKET
    assert not AuditEvent.objects.filter(action__in=[LINK_EVENT, FORM_EVENT]).exists()


@pytest.mark.parametrize(
    "kind,key,value,event,access_kind",
    [
        ("answer", "reference", ANSWER, FORM_EVENT, AccessKind.PATIENT_ANSWER),
        ("person_key", "registry", PERSON_KEY, LINK_EVENT, AccessKind.PERSON_KEY),
    ],
)
def test_single_value_and_its_three_history_records(
    case, policy, connect, client, monkeypatch, kind, key, value, event, access_kind
):
    reader = connect(case.staff, patient=True)
    targets = {"answer": case.answer(captured=False), "person_key": case.attach()}
    target = targets[kind]
    # The transport owns Activity. Supply the same approved reader in process.
    monkeypatch.setattr(authorization, "authorize_call", lambda _: (reader, policy, 0))
    args = {"number": case.ticket.number, "kind": kind, "key": key}
    response = client.post(
        "/mcp",
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "patient_value", "arguments": args},
        },
        content_type="application/json",
        secure=True,
        headers={"Accept": "application/json, text/event-stream"},
    )
    data = response.json()["result"]["structuredContent"]
    assert set(data) == {"value", "url"} and data["value"] == value
    call = Activity.objects.get()
    opened = AccessRecord.objects.get()
    reveal = AuditEvent.objects.get(action__in=[LINK_EVENT, FORM_EVENT])
    assert reveal.action == event and reveal.actor == opened.account == call.account == case.staff
    assert reveal.after["assistant_connection_id"] == opened.assistant_connection_id == reader.pk
    assert reveal.request_ref == opened.request_ref == call.request_ref == response["X-Request-ID"]
    assert opened.kind == access_kind and opened.ticket_id == case.ticket.pk
    assert opened.object_type == target._meta.label_lower and opened.object_id == str(target.pk)
    assert call.connection == reader and call.operation == "patient_value"
    assert call.action == Activity.Action.CALL and call.outcome == Activity.Outcome.ALLOWED
    assert call.object_type == case.ticket._meta.label_lower and call.object_id == str(
        case.ticket.pk
    )
    assert call.classes == ["facts", "patient"] and call.row_count is None
    history = str(Activity.objects.values().get())
    assert all(text not in history for text in (key, case.ticket.number, ANSWER, PERSON_KEY))


def test_scope_change_during_a_patient_read_discards_the_answer(case, policy, connect, monkeypatch):
    reader = connect(case.staff, patient=True)
    case.answer()
    lookup = patient._answer

    def reclassify(ticket, key):
        answer = lookup(ticket, key)
        RequestCategory.objects.filter(pk=case.category.pk).update(is_restricted=True)
        return answer

    monkeypatch.setattr(patient, "_answer", reclassify)
    args = {"number": case.ticket.number, "kind": "answer", "key": "reference"}
    call = registry.invoke(reader, policy, "patient_value", args)
    assert call.outcome == Activity.Outcome.NOT_FOUND and "structuredContent" not in call.result
    assert not AccessRecord.objects.exists()
    assert not AuditEvent.objects.filter(action=FORM_EVENT).exists()


def test_access_record_failure_rolls_back_the_reveal(case, policy, connect, monkeypatch):
    reader = connect(case.staff, patient=True)
    case.answer()

    def fail(**kwargs):
        assert AuditEvent.objects.filter(action=FORM_EVENT).exists()
        raise RuntimeError("Could not record access")

    monkeypatch.setattr(AccessRecord.objects, "create", fail)
    args = {"number": case.ticket.number, "kind": "answer", "key": "reference"}
    with pytest.raises(RuntimeError, match="Could not record access"):
        registry.invoke(reader, policy, "patient_value", args)
    assert not AuditEvent.objects.filter(action=FORM_EVENT).exists()
