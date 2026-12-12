"""Configure an inbound integration in the administrator workspace."""

import secrets
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

from clients.models import Client, ClientSite
from inbound import services
from inbound.models import Connection, Scope
from links.models import ExternalSystem, SystemKind
from request_forms.models import FieldKind, RequestTemplate, TemplateField
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db(transaction=True)


def screenshot(page, request, view, name):
    if directory := request.config.getoption("--screenshots-dir"):
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        size = "phone" if view.phone else "desktop"
        page.screenshot(path=output / f"api-{name}-{view.theme}-{size}.png")


def test_connect_scope_and_revoke_an_external_system(page: Page, request, view):
    password = secrets.token_urlsafe(18)
    admin = make_user("e2e-inbound-admin", password, "admin")
    source = ExternalSystem.objects.create(
        name="Example source system", key="example-source", kind=SystemKind.OPENBGA
    )
    org = Client.objects.create(name="Example clinic", account_number="EX-3")
    ClientSite.objects.create(client=org, name="Main", code="EX-MAIN")
    group = RequestCategory.objects.create(key="example-logistics", name="Example logistics")
    category = RequestCategory.objects.create(key="example-pickup", name="Pickup", parent=group)
    template = RequestTemplate.objects.create(
        key="example-pickup", name="Example pickup", category=category
    )
    TemplateField.objects.create(
        template=template, key="ready-time", label="Ready time", kind=FieldKind.DATETIME
    )

    # The live server runs on HTTP. Simulate the deployment's trusted TLS-terminating proxy
    # for these pages. Unit tests submit issuance, so no bearer value enters a browser trace.
    def simulate_https_read(route):
        if route.request.method == "GET":
            route.continue_(headers={**route.request.headers, "x-forwarded-proto": "https"})
        else:
            route.continue_()

    page.route("**/setup/systems/inbound/**", simulate_https_read)
    sign_in(page, admin.username, password)
    page.goto(reverse("links:system-list"))
    page.get_by_role("link", name="Inbound API", exact=True).click()
    expect(page.get_by_role("heading", name="Inbound API", exact=True)).to_be_visible()
    screenshot(page, request, view, "overview")
    page.get_by_role("link", name=f"Connect system: {source.name}").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Connect system", exact=True).click()
    expect(page.get_by_text("System connected.", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name=source.name, exact=True)).to_be_visible()

    page.get_by_role("link", name="Edit access policy").press("Enter")
    expect(dialog).to_be_visible()
    pick(field(dialog, "Client organizations"), label="Example clinic (EX-3)")
    pick(field(dialog, "Client sites"), label="Example clinic / Main (EX-MAIN)")
    pick(field(dialog, "Ticket categories"), label="Example logistics / Pickup")
    pick(field(dialog, "Order and pickup categories"), label="Example logistics / Pickup")
    pick(field(dialog, "Order and pickup fields"), label="Example pickup / Ready time (ready-time)")
    field(dialog, "Snapshot keys").fill("state\nready-at")
    field(dialog, "Reason").fill("Set up the pickup integration.")
    dialog.get_by_text("Ticket access", exact=True).scroll_into_view_if_needed()
    screenshot(page, request, view, "policy")
    dialog.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Access policy saved.", exact=True)).to_be_visible()
    policy = page.get_by_role("region", name="Access policy")
    expect(
        policy.get_by_text("Example pickup / Ready time (ready-time)", exact=True)
    ).to_be_visible()
    expect(policy.get_by_text("ready-at, state", exact=True)).to_be_visible()
    screenshot(page, request, view, "detail")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")

    page.get_by_role("button", name="Help", exact=True).click()
    expect(
        page.get_by_text(
            "A token's scopes and the system's current policy both apply to its calls."
        )
    ).to_be_visible()
    page.keyboard.press("Escape")

    page.get_by_role("link", name="Issue token").click()
    expect(page.get_by_role("heading", name="Issue token", exact=True)).to_be_visible()
    expect(dialog).not_to_be_visible()
    expect(field(page, "Expires at")).to_be_visible()
    expect(page.get_by_role("checkbox", name="Read supply orders and pickups")).to_be_visible()
    page.get_by_role("link", name="Cancel", exact=True).click()

    connection = Connection.objects.get(system=source)
    token, _ = services.issue_token(
        actor=admin,
        connection_id=connection.pk,
        scopes=[Scope.ORDERS],
        expires_at=timezone.now() + timedelta(days=30),
    )
    page.reload()
    page.get_by_role("link", name=f"Revoke token {token.pk}").press("Enter")
    field(dialog, "Reason").fill("Pilot integration ended.")
    dialog.get_by_role("button", name="Revoke token", exact=True).click()
    expect(page.get_by_text("Token revoked.", exact=True)).to_be_visible()
    token.refresh_from_db()
    assert token.revoked_by == admin
    if view.phone:
        for width in (360, 430):
            page.set_viewport_size({"width": width, "height": view.viewport["height"]})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    assert not page.console_errors
