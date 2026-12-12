"""Browser journeys use a registered synthetic assistant and a loopback callback."""

import re
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field
from playwright.sync_api import expect

from accounts.models import User
from assistants.models import Client, Connection, Policy

CALLBACK = "https://reader.example/return"


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.confirmation
def test_approve_and_disconnect(page, demo, sign_in_as, settings, live_server, view):
    settings.PUBLIC_URL = "https://lab.example"
    settings.ASSISTANT_DEMO_CLIENTS = ("example-reader",)
    settings.CSRF_TRUSTED_ORIGINS = [live_server.url]
    sign_in_as("technical")
    user = User.objects.get(username="demo_technical")
    Policy.objects.create(
        changed_by=user,
        is_enabled=True,
        roles=["technical"],
        groups=["tickets"],
        classes=["text", "contacts"],
    )
    callback = live_server.url.replace("localhost", "127.0.0.1") + reverse("health")
    Client.objects.create(
        client_id="example-reader", name="Example reader", redirect_uris=[callback], changed_by=user
    )
    # Simulate the deployment's HTTPS terminator on the local application only.
    page.route(
        "**/oauth/authorize*",
        lambda route: route.continue_(
            headers={**route.request.headers, "X-Forwarded-Proto": "https"}
        ),
    )
    params = {
        "client_id": "example-reader",
        "redirect_uri": callback,
        "resource": settings.PUBLIC_URL + "/mcp",
        "response_type": "code",
        "code_challenge_method": "S256",
        "code_challenge": "b" * 43,
    }
    page.goto(reverse("assistants:authorize") + "?" + urlencode(params))
    expect(page.get_by_text("Example reader", exact=True)).to_be_visible()
    expect(page.get_by_text(urlsplit(callback).netloc, exact=True)).to_be_visible()
    fits(page)
    page.get_by_role("button", name="Help", exact=True).press("Enter")
    help_dialog = page.get_by_role("dialog", name="Page documentation")
    expect(help_dialog).to_contain_text("Approve a request you started")
    help_dialog.get_by_role("button", name="Close documentation").press("Enter")
    text = field(page, "Text people wrote")
    expect(text).not_to_be_checked()
    text.press("Space")
    field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Approve connection").press("Enter")
    expect(page).to_have_url(re.compile(re.escape(callback) + r"\?code="))
    row = Connection.objects.get(user=user)
    assert row.classes == ["facts", "text"] and not row.patient
    page.goto(reverse("assistants:connections"))
    fits(page)
    page.get_by_role("button", name=re.compile("End connection to Example reader")).press("Enter")
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name=re.compile("End connection")).press("Enter")
    expect(page.get_by_text("Ended the connection to Example reader.")).to_be_visible()
    row.refresh_from_db()
    assert row.ended_by == user


@pytest.mark.confirmation
def test_administrator_ends_a_connection(page, demo, sign_in_as, view):
    sign_in_as("admin")
    row = Connection.objects.create(
        user=User.objects.get(username="demo_technical"),
        client_name="Example reader",
        client_id="example-reader",
        redirect_uri=CALLBACK,
        resource="https://lab.example/mcp",
        expires_at=timezone.now() + timedelta(days=30),
    )
    page.goto(reverse("assistants:all-connections"))
    fits(page)
    page.get_by_role("link", name=re.compile("End connection to Example reader")).press("Enter")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("demo_technical")
    field(dialog, "Reason").fill("Retiring this assistant")
    field(dialog, "Your password").fill(demo.password)
    dialog.get_by_role("button", name="End connection").press("Enter")
    expect(page.get_by_text("Ended the connection to Example reader.")).to_be_visible()
    row.refresh_from_db()
    assert row.ended_by.username == "demo_admin" and row.end_reason == "Retiring this assistant"
