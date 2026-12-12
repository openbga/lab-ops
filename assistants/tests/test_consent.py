"""Only synthetic browser-to-application approvals. Never follow an assistant redirect."""

from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from assistants.models import Activity, Client, Connection, DeskAction, Policy
from clients.models import Client as Organization
from clients.models import PortalAccess
from tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db
ISSUER = "https://lab.example"
ALL_SCOPES = (
    "mcp:read mcp:add_internal_note mcp:take_ticket mcp:portal_reply "
    "mcp:log_ticket mcp:portal_raise_ticket"
)
DESTINATION = "https://reader.example/connect?theme=light"
LOCAL = "http://127.0.0.1:52801/connect"
REQUEST = {
    "client_id": "example-reader",
    "redirect_uri": DESTINATION,
    "state": "synthetic +/= decision",
    "resource": ISSUER + "/mcp",
    "response_type": "code",
    "scope": "mcp:read",
    "code_challenge": "a" * 43,
    "code_challenge_method": "S256",
}


@pytest.fixture
def person(client, settings):
    settings.PUBLIC_URL = ISSUER
    account = User.objects.create_user("reviewer", "reviewer@example.invalid", PASSWORD)
    account.groups.add(Group.objects.get_or_create(name="technical")[0])
    Policy.objects.create(
        is_enabled=True,
        roles=["technical"],
        groups=["tickets"],
        classes=["text", "contacts"],
        changed_by=account,
    )
    Client.objects.create(
        client_id=REQUEST["client_id"],
        name="Example reader",
        changed_by=account,
        redirect_uris=[DESTINATION, LOCAL],
    )
    client.force_login(account)
    return account


def start(client, **changes):
    return client.get(reverse("assistants:authorize"), REQUEST | changes, secure=True)


def decide(client, page, **changes):
    choice = {"approval": page.context["form"]["approval"].value(), "decision": "approve"}
    return client.post(reverse("assistants:authorize"), choice | changes, secure=True)


def answer(response):
    assert response.status_code == 302
    assert "no-store" in response["Cache-Control"]
    assert response["Referrer-Policy"] == "no-referrer"
    url = urlsplit(response.url)
    assert url.netloc == "reader.example" and url.path == "/connect"
    result = parse_qs(url.query)
    assert result.pop("iss") == [ISSUER]
    assert result.pop("state") == [REQUEST["state"]]
    assert result.pop("theme") == ["light"]
    return result


@pytest.mark.confirmation
def test_approval_needs_confirmation_and_keeps_only_selected_fields(client, person):
    page = start(client)
    assert page.status_code == 200
    assert "Example reader" in page.text and "reader.example" in page.text
    assert 'name="patient"' not in page.text
    missing = decide(client, page, text="on")
    assert "Enter your password" in missing.text
    assert not Connection.objects.exists()
    decision = decide(client, missing, text="on", confirm_password=PASSWORD)
    assert set(answer(decision)) == {"code"}
    row = Connection.objects.get()
    assert row.user == person and row.redirect_uri == DESTINATION
    assert row.classes == ["facts", "text"] and not row.patient
    assert Activity.objects.get(connection=row).action == Activity.Action.APPROVAL
    assert decide(client, page).status_code == 400
    assert Connection.objects.count() == 1


def test_sign_in_and_off_switch(client, person):
    client.logout()
    response = start(client)
    assert urlsplit(response.url).path == reverse("account_login")
    Policy.objects.update(is_enabled=False)
    assert start(client).status_code == 404


@pytest.mark.confirmation
def test_decline_needs_no_confirmation(client, person):
    local = start(client, redirect_uri=LOCAL)
    assert local.context["local"] and "Return to this computer" in local.text
    page = start(client)
    assert not page.context["local"]
    assert answer(decide(client, page, decision="deny")) == {"error": ["access_denied"]}
    assert not Connection.objects.exists()
    event = Activity.objects.get()
    assert (event.action, event.account) == (Activity.Action.REFUSAL, person)
    assert event.client_name == "Example reader"


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"scope": "more"}, "invalid_scope"),
        ({"scope": "mcp:take_ticket"}, "invalid_scope"),
        ({"scope": "mcp:read mcp:unknown"}, "invalid_scope"),
        ({"scope": "mcp:read mcp:take_ticket mcp:take_ticket"}, "invalid_scope"),
        ({"scope": "mcp:read\tmcp:take_ticket"}, "invalid_scope"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": ""}, "invalid_request"),
        ({"resource": ISSUER + "/other"}, "invalid_target"),
        ({"resource": [ISSUER + "/mcp"] * 2}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
    ],
)
def test_protocol_error_only_goes_to_known_client(client, person, change, error):
    assert answer(start(client, **change)) == {"error": [error]}
    assert Activity.objects.get().outcome == Activity.Outcome.INVALID


@pytest.mark.parametrize(
    "change",
    [
        {"client_id": "unknown"},
        {"redirect_uri": DESTINATION + "&extra=value"},
        {"redirect_uri": [DESTINATION, LOCAL]},
        {"state": ["first", "second"]},
    ],
)
def test_no_redirect_on_unresolved_request(client, person, change):
    response = start(client, **change)
    assert response.status_code == 400 and "Location" not in response
    assert not Connection.objects.exists()


def test_decision_bound_to_page_and_current_offer(client, person):
    page = start(client)
    assert answer(decide(client, page, patient="on")) == {"error": ["invalid_request"]}
    page = start(client)
    Policy.objects.update(classes=["text", "contacts", "links"])
    assert answer(decide(client, page)) == {"error": ["access_denied"]}
    page = start(client)
    Policy.objects.update(revision=2)
    assert answer(decide(client, page)) == {"error": ["access_denied"]}
    page = start(client)
    person.groups.clear()
    assert answer(decide(client, page)) == {"error": ["access_denied"]}
    assert not Connection.objects.exists()


def test_patient_information_needs_separate_approval(client, person):
    person.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    Client.objects.update(
        allow_patient=True,
        agreed_by=person,
        agreed_at=timezone.now(),
        agreement="Example agreement",
    )
    page = start(client)
    assert 'name="patient"' in page.text
    assert "code" in answer(decide(client, page))
    assert not Connection.objects.get().patient
    assert "code" in answer(decide(client, start(client), patient="on"))
    assert Connection.objects.filter(patient=True).count() == 1


def test_browser_return_preserves_state_and_has_a_manual_link(client, person):
    page = start(client)
    result = client.post(
        reverse("assistants:authorize"),
        {"approval": page.context["form"]["approval"].value(), "decision": "deny"},
        secure=True,
        headers={"Accept": "text/html"},
    )
    assert result.status_code == 200
    assert result["Referrer-Policy"] == "no-referrer" and "no-store" in result["Cache-Control"]
    destination = result.context["destination"]
    assert result["Refresh"] == "0; url=" + destination
    url = urlsplit(destination)
    assert url.netloc == "reader.example"
    assert parse_qs(url.query) == {
        "theme": ["light"],
        "state": [REQUEST["state"]],
        "error": ["access_denied"],
        "iss": [ISSUER],
    }
    assert "Continue</a>" in result.text


def test_portal_request_needs_laboratory_permission_and_current_access(client, person):
    organization = Organization.objects.create(name="Example clinic")
    portal = User.objects.create_user("portal", "portal@example.invalid", client=organization)
    client.force_login(portal)
    assert answer(start(client)) == {"error": ["access_denied"]}
    Policy.objects.update(allow_portal=True)
    assert answer(start(client)) == {"error": ["access_denied"]}
    access = PortalAccess.objects.create(user=portal, client=organization, whole_organization=True)
    page = start(client)
    assert page.status_code == 200 and 'name="patient"' not in page.text
    access.delete()
    assert answer(decide(client, page)) == {"error": ["access_denied"]}
    assert not Connection.objects.exists()


def test_identity_only_approval_does_not_offer_unrelated_classes(client, person):
    Policy.objects.update(groups=[])
    page = start(client)
    assert page.status_code == 200
    assert {"contacts", "links", "text", "patient"}.isdisjoint(page.context["form"].fields)
    assert "code" in answer(decide(client, page))
    row = Connection.objects.get()
    assert row.tools == ["whoami"] and row.classes == ["facts"]


@pytest.mark.confirmation
@pytest.mark.parametrize("approved", [DeskAction.NOTE, DeskAction.LOG])
def test_staff_approve_actions_individually_after_confirmation(client, person, approved):
    Policy.objects.update(actions=DeskAction.values)
    page = start(client, scope=ALL_SCOPES)
    assert "It cannot make changes" not in page.text
    assert "Changes in your name" in page.text and "Ticket actions (optional)" in page.text
    form = page.context["form"]
    for action in (DeskAction.NOTE, DeskAction.TAKE, DeskAction.LOG):
        assert action.label in page.text
        assert not form[action].value()
    assert {DeskAction.REPLY, DeskAction.RAISE}.isdisjoint(form.fields)
    assert "routing choices" in page.text and "staff-only first note" in page.text
    assert "ticket_categories" not in page.context["offer"].tools
    missing = decide(client, page, **{approved: "on"})
    assert missing.context["form"][approved].value()
    assert not Connection.objects.exists()
    decision = decide(client, missing, confirm_password=PASSWORD, **{approved: "on"})
    assert "code" in answer(decision)
    row = Connection.objects.get()
    assert set(row.tools).intersection(DeskAction) == {approved}
    assert ("ticket_categories" in row.tools) == (approved == DeskAction.LOG)
    assert {"portal_get_service", "get_client"}.isdisjoint(row.tools)
    assert row.classes == ["facts"] and not row.patient
    summary = client.get(reverse("assistants:connections"))
    assert f"<td>{approved.label}</td>" in summary.text


def test_only_explicitly_requested_and_enabled_actions_are_offered(client, person):
    page = start(client, scope=ALL_SCOPES)
    assert "It cannot make changes" in page.text
    assert answer(decide(client, page, take_ticket="on")) == {"error": ["invalid_request"]}
    Policy.objects.update(actions=DeskAction.values)
    no_scope = REQUEST.copy()
    del no_scope["scope"]
    page = client.get(reverse("assistants:authorize"), no_scope, secure=True)
    assert "It cannot make changes" in page.text
    assert "code" in answer(decide(client, page))
    assert "code" in answer(decide(client, start(client, scope=ALL_SCOPES)))
    assert not Connection.objects.filter(
        tools__overlap=[*DeskAction.values, "ticket_categories", "portal_get_service"]
    ).exists()
    for submission in (
        {"add_internal_note": "on"},
        {"portal_reply": "on"},
        {"log_ticket": "on"},
        {"portal_raise_ticket": "on"},
        {"take_ticket": "yes"},
    ):
        page = start(client, scope="mcp:read mcp:take_ticket")
        assert set(page.context["form"].fields).intersection(DeskAction) == {DeskAction.TAKE}
        assert answer(decide(client, page, **submission)) == {"error": ["invalid_request"]}
    page = start(client, scope="mcp:read mcp:take_ticket")
    assert decide(client, page, take_ticket=["on", "on"]).status_code == 400
    assert Connection.objects.count() == 2


def test_signed_review_binds_the_action_offer(client, person):
    Policy.objects.update(actions=[DeskAction.TAKE])
    page = start(client, scope=ALL_SCOPES)
    Policy.objects.update(actions=[DeskAction.NOTE, DeskAction.TAKE])
    assert answer(decide(client, page, take_ticket="on")) == {"error": ["access_denied"]}
    page = start(client, scope=ALL_SCOPES)
    Policy.objects.update(actions=[])
    assert answer(decide(client, page, take_ticket="on")) == {"error": ["access_denied"]}
    assert not Connection.objects.exists()


@pytest.mark.parametrize("approved", [DeskAction.REPLY, DeskAction.RAISE])
def test_portal_can_only_approve_portal_ticket_actions(client, person, approved):
    organization = Organization.objects.create(name="Example clinic")
    portal = User.objects.create_user("portal", "portal@example.invalid", client=organization)
    PortalAccess.objects.create(user=portal, client=organization, whole_organization=True)
    Policy.objects.update(allow_portal=True, actions=DeskAction.values)
    client.force_login(portal)
    page = start(client, scope=ALL_SCOPES)
    form = page.context["form"]
    actions = {DeskAction.REPLY, DeskAction.RAISE}
    assert set(form.fields).intersection(DeskAction) == actions
    assert all(not form[action].value() for action in actions)
    assert "reopen the ticket" in page.text
    assert "fields without a patient mark" in page.text and "available sites" in page.text
    assert "portal_get_service" not in page.context["offer"].tools
    assert "code" in answer(decide(client, page, **{approved: "on"}))
    row = Connection.objects.get()
    assert row.user == portal and set(row.tools).intersection(DeskAction) == {approved}
    assert ("portal_get_service" in row.tools) == (approved == DeskAction.RAISE)
    assert "ticket_categories" not in row.tools
