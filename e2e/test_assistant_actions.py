"""Approve ticket actions in Chromium and read the resulting synthetic ticket records."""

import re
from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.test import Client as HttpClient
from django.urls import reverse
from helpers import field, sign_in, wait_until_true
from playwright.sync_api import expect

from accounts.models import User
from assistants.models import Client, Connection, DeskAction, Policy
from assistants.transport import CAPABILITIES, CURRENT, PROTOCOL
from desk.models import Channel, EntryKind, Status
from desk.services import create_request
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]

ISSUER = "https://lab.example"
RESOURCE = f"{ISSUER}/mcp"
VERIFIER = "example-verifier-for-local-assistant-approval"
CHALLENGE = urlsafe_b64encode(sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
STAFF_ID = "example-desk-helper"
PORTAL_ID = "example-portal-helper"
STAFF_NAME = "Example desk helper"
PORTAL_NAME = (
    "Example client helper for supply and collection questions "
    "(SyntheticCourierCollectionAndReplacementContainerGuide)"
)
OPENING_MESSAGE = "The sample container label came loose."
INTERNAL_NOTE = "Keep two spare labels at reception for the next collection."
PORTAL_REPLY = "The courier can collect the replacement container tomorrow."


@pytest.fixture
def callback(page, live_server, settings):
    settings.PUBLIC_URL = ISSUER
    settings.ASSISTANT_DEMO_CLIENTS = (STAFF_ID, PORTAL_ID)
    settings.CSRF_TRUSTED_ORIGINS = [live_server.url]
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    callback = live_server.url.replace("localhost", "127.0.0.1") + reverse("health")
    local_hosts = {urlsplit(url).netloc for url in (live_server.url, callback)}

    def route_local(route):
        url = urlsplit(route.request.url)
        if url.netloc not in local_hosts:
            route.abort()
        elif url.path == reverse("assistants:authorize"):
            # Simulate HTTPS termination only on the local authorization endpoint.
            route.continue_(headers={**route.request.headers, "X-Forwarded-Proto": "https"})
        else:
            route.continue_()

    page.route("**/*", route_local)
    return callback


@pytest.fixture
def laid_out(page, request, theme):
    def check(name, *, connection_list=False):
        initial_size = page.viewport_size
        for width in (360, 430, 1280):
            page.set_viewport_size({"width": width, "height": 880})
            # A responsive toolbar or a focused Help tooltip can still be settling after resize.
            wait_until_true(page, "document.documentElement.scrollWidth <= innerWidth", timeout=3)
            if output := request.config.getoption("--screenshots-dir"):
                directory = Path(output)
                directory.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=directory / f"{name}-{width}-{theme}.png", full_page=True)
            if connection_list:
                table = page.locator(".vr-table-wrap")
                assert table.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), (
                    name,
                    width,
                    theme,
                )
        page.set_viewport_size(initial_size)
        assert not page.console_errors, page.console_errors

    return check


def page_help(page, title, text, capture=None):
    button = page.get_by_role("button", name="Help", exact=True)
    button.press("Enter")
    drawer = page.get_by_role("dialog", name="Page documentation")
    heading = drawer.get_by_role("heading", name=title, exact=True)
    expect(heading).to_be_focused()
    expect(drawer).to_contain_text(text)
    if capture:
        capture()
    drawer.get_by_role("button", name="Close documentation").press("Enter")
    expect(drawer).to_be_hidden()
    expect(button).to_be_focused()


def open_ticket(portal):
    group = RequestCategory.objects.create(key="example-assistant-actions", name="Example intake")
    category = RequestCategory.objects.create(
        key="example-assistant-actions-supplies",
        name="Container supplies",
        parent=group,
        default_team=Team.objects.get(slug="client-services"),
        client_may_raise=True,
    )
    return create_request(
        actor=portal,
        category=category,
        site=portal.client.sites.filter(is_active=True).first(),
        subject="Replacement sample container",
        first_entry_kind=EntryKind.REPLY,
        first_entry_body=OPENING_MESSAGE,
        channel=Channel.PORTAL,
    )


def enable_actions(page, password, laid_out):
    sign_in(page, "demo_admin", password)
    page.goto(reverse("assistants:settings"))
    page_help(page, "Assistant access", "Offer a ticket action", lambda: laid_out("policy-help"))
    opener = page.get_by_role("link", name="Edit assistant access", exact=True)
    opener.press("Enter")
    edit = page.get_by_role("dialog", name="Edit assistant access")
    expect(field(edit, "Enable assistant access")).to_be_focused()
    page.keyboard.press("Escape")
    expect(edit).to_be_hidden()
    expect(opener).to_be_focused()
    opener.press("Enter")
    expect(field(edit, "Enable assistant access")).to_be_focused()
    for label in ("Enable assistant access", "Client services", "Allow portal accounts", "Tickets"):
        field(edit, label).press("Space")
        expect(field(edit, label)).to_be_checked()
    for action in DeskAction:
        expect(field(edit, action.label)).not_to_be_checked()
    field(edit, DeskAction.NOTE.label).press("Space")
    expect(field(edit, DeskAction.NOTE.label)).to_be_checked()
    expect(field(edit, DeskAction.TAKE.label)).not_to_be_checked()
    expect(field(edit, DeskAction.REPLY.label)).not_to_be_checked()
    field(edit, DeskAction.TAKE.label).press("Space")
    field(edit, DeskAction.REPLY.label).press("Space")
    laid_out("policy-edit")
    field(edit, "Reason").fill("Enable assistant actions for the exercise.")
    field(edit, "Your password").fill(password)
    edit.get_by_role("button", name="Save changes").press("Enter")
    expect(edit).to_be_hidden()
    expect(page.get_by_text("Assistant access saved.", exact=True)).to_be_visible()
    assert set(Policy.objects.get().actions) == set(DeskAction)
    expect(page.get_by_role("main")).to_contain_text(DeskAction.REPLY.label)
    laid_out("policy")


def approve(page, client, callback, password, *, offered, chosen, capture=None):
    params = {
        "client_id": client.client_id,
        "redirect_uri": callback,
        "resource": RESOURCE,
        "response_type": "code",
        "code_challenge_method": "S256",
        "code_challenge": CHALLENGE,
        "scope": " ".join(["mcp:read", *(f"mcp:{action}" for action in DeskAction)]),
    }
    page.goto(reverse("assistants:authorize") + "?" + urlencode(params))
    expect(page.get_by_text(client.name, exact=True)).to_be_visible()
    for action in DeskAction:
        checkbox = page.get_by_role("checkbox", name=action.label, exact=True)
        if action not in offered:
            expect(checkbox).to_have_count(0)
        else:
            expect(checkbox).to_be_visible()
            expect(checkbox).not_to_be_checked()
    if capture:
        page_help(page, "Connect an assistant", "Each box starts unchecked.")
        capture()
    for action in chosen:
        checkbox = page.get_by_role("checkbox", name=action.label, exact=True)
        checkbox.press("Space")
        expect(checkbox).to_be_focused()
        expect(checkbox).to_be_checked()
    password_field = field(page, "Your password")
    if password_field.count():
        password_field.fill(password)
    page.get_by_role("button", name="Approve connection").press("Enter")
    expect(page).to_have_url(re.compile(re.escape(callback) + r"\?code="))
    code = parse_qs(urlsplit(page.url).query)["code"][0]
    response = HttpClient().post(
        reverse("assistants:token"),
        urlencode(
            {
                "grant_type": "authorization_code",
                "client_id": client.client_id,
                "resource": RESOURCE,
                "redirect_uri": callback,
                "code": code,
                "code_verifier": VERIFIER,
            }
        ),
        content_type="application/x-www-form-urlencoded",
        secure=True,
    )
    assert response.status_code == 200
    grant = response.json()
    assert set(grant["scope"].split()) == {"mcp:read", *(f"mcp:{action}" for action in chosen)}
    return grant["access_token"]


def change_ticket(token, ticket, action, *, body=None):
    arguments = {
        "number": ticket.number,
        "expected_revision": ticket.revision,
        "idempotency_key": f"example-journey-{action}",
    }
    if body is not None:
        arguments["body"] = body
    response = HttpClient().post(
        reverse("assistants:mcp"),
        {
            "jsonrpc": "2.0",
            "id": "browser-journey",
            "method": "tools/call",
            "params": {
                "_meta": {PROTOCOL: CURRENT, CAPABILITIES: {}},
                "name": action.value,
                "arguments": arguments,
            },
        },
        content_type="application/json",
        secure=True,
        headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}",
            "MCP-Protocol-Version": CURRENT,
            "Mcp-Method": "tools/call",
            "Mcp-Name": action.value,
        },
    )
    assert response.status_code == 200
    result = response.json()["result"]
    assert not result.get("isError"), result
    ticket.refresh_from_db()
    detail = (
        reverse("portal:request-detail", args=[ticket.number])
        if action == DeskAction.REPLY
        else reverse("desk:request-detail", args=[ticket.pk])
    )
    assert result["structuredContent"] == {
        "number": ticket.number,
        "revision": ticket.revision,
        "url": ISSUER + detail,
    }
    return detail


@pytest.mark.parametrize(("theme", "initial_width"), [("light", 1280), ("dark", 360)])
def test_approve_and_review_ticket_actions(page, callback, demo, laid_out, theme, initial_width):
    page.emulate_media(color_scheme=theme)
    page.set_viewport_size({"width": initial_width, "height": 880})
    admin = User.objects.get(username="demo_admin")
    staff = User.objects.get(username="demo_client_services")
    portal = User.objects.get(username="demo_client")
    staff_client, portal_client = [
        Client.objects.create(
            client_id=client_id, name=name, changed_by=admin, redirect_uris=[callback]
        )
        for client_id, name in ((STAFF_ID, STAFF_NAME), (PORTAL_ID, PORTAL_NAME))
    ]
    ticket = open_ticket(portal)
    enable_actions(page, demo.password, laid_out)

    page.context.clear_cookies()
    sign_in(page, staff.username, demo.password)
    staff_actions = (DeskAction.NOTE, DeskAction.TAKE)
    approve(page, staff_client, callback, demo.password, offered=staff_actions, chosen=())
    staff_token = approve(
        page,
        staff_client,
        callback,
        demo.password,
        offered=staff_actions,
        chosen=staff_actions,
        capture=lambda: laid_out("staff-consent"),
    )
    page.goto(reverse("assistants:connections"))
    rows = page.get_by_role("row").filter(has_text=STAFF_NAME)
    expect(rows.filter(has_text="Read only")).to_have_count(1)
    granted = rows.filter(has_text=DeskAction.NOTE.label)
    expect(granted).to_contain_text(DeskAction.TAKE.label)
    expect(granted).not_to_contain_text(DeskAction.REPLY.label)
    page_help(page, "Assistant connections", "Approved ticket actions")
    laid_out("staff-connections", connection_list=True)

    change_ticket(staff_token, ticket, DeskAction.NOTE, body=INTERNAL_NOTE)
    staff_detail = change_ticket(staff_token, ticket, DeskAction.TAKE)
    assert ticket.assignee == staff

    page.context.clear_cookies()
    sign_in(page, portal.username, demo.password)
    portal_token = approve(
        page,
        portal_client,
        callback,
        demo.password,
        offered=(DeskAction.REPLY,),
        chosen=(DeskAction.REPLY,),
        capture=lambda: laid_out("portal-consent"),
    )
    page.goto(reverse("assistants:connections"))
    granted = page.get_by_role("row").filter(has_text=PORTAL_NAME)
    expect(granted).to_contain_text(DeskAction.REPLY.label)
    expect(granted).not_to_contain_text(DeskAction.NOTE.label)
    laid_out("portal-connections", connection_list=True)

    portal_detail = change_ticket(portal_token, ticket, DeskAction.REPLY, body=PORTAL_REPLY)
    assert ticket.status == Status.OPEN
    page.goto(portal_detail)
    conversation = page.get_by_role("region", name="Conversation")
    expect(conversation).to_contain_text(OPENING_MESSAGE)
    reply = conversation.get_by_role("listitem").filter(has_text=PORTAL_REPLY)
    expect(reply).to_contain_text(f"Via assistant {PORTAL_NAME}")
    expect(conversation).not_to_contain_text(INTERNAL_NOTE)
    expect(conversation).not_to_contain_text(STAFF_NAME)
    page_help(page, "Ticket", "Via assistant", lambda: laid_out("portal-ticket-help"))
    laid_out("portal-ticket")

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(staff_detail)
    conversation = page.get_by_role("region", name="Conversation")
    note = conversation.get_by_role("listitem").filter(has_text=INTERNAL_NOTE)
    expect(note).to_contain_text(f"Via assistant {STAFF_NAME}")
    reply = conversation.get_by_role("listitem").filter(has_text=PORTAL_REPLY)
    expect(reply).to_contain_text(f"Via assistant {PORTAL_NAME}")
    expect(conversation.get_by_text(f"Via assistant {STAFF_NAME}")).to_have_count(2)
    page_help(page, "Ticket", "Via assistant")
    laid_out("staff-ticket")

    page.get_by_role("button", name="More", exact=True).press("Enter")
    page.get_by_role("link", name="Export ticket", exact=True).press("Enter")
    with page.expect_navigation() as navigation:
        page.get_by_role("button", name="Printable record", exact=True).press("Enter")
    assert navigation.value.ok
    expect(page.get_by_role("article").filter(has_text=PORTAL_REPLY)).to_contain_text(
        f"Via assistant {PORTAL_NAME}"
    )
    expect(page.get_by_role("article").filter(has_text=INTERNAL_NOTE)).to_contain_text(
        f"Via assistant {STAFF_NAME}"
    )
    laid_out("printable-record")

    page.goto(reverse("audit_review:assistants"))
    report = page.get_by_role("table", name="Audit review: assistants")
    for action in DeskAction:
        row = report.get_by_role("row").filter(has_text=action.value)
        expect(row).to_contain_text(PORTAL_NAME if action == DeskAction.REPLY else STAFF_NAME)
        expect(row).to_contain_text(ticket.number)
        expect(row).to_contain_text("Allowed")
    expect(report).not_to_contain_text(INTERNAL_NOTE)
    expect(report).not_to_contain_text(PORTAL_REPLY)
    laid_out("audit-review")
    assert Connection.objects.count() == 3
