"""Follow a team's laboratory, switch display zone and return to Automatic."""

import re
import secrets

import pytest
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

from locations.services import save_laboratory
from teams.services import add_member, create_team

pytestmark = pytest.mark.django_db(transaction=True)


def test_display_time_zone(page: Page):
    password = secrets.token_urlsafe(18)
    staff = make_user("local-reader", password, "technical")
    admin = make_user("local-manager", password, "admin")
    lab = save_laboratory(
        actor=admin,
        name="Harbor",
        code="HBR",
        all_regions=True,
        regions=[],
        timezone="Europe/Paris",
    )
    team = create_team(actor=admin, name="Harbor desk", laboratory=lab)
    add_member(actor=admin, team=team, user=staff)
    sign_in(page, staff.username, password)
    expect(page.locator(".vr-dateline")).to_contain_text(re.compile("CEST|CET"))
    account = page.get_by_role("button", name=re.compile("E2E local-reader|Account"))
    account.press("Enter")
    page.get_by_role("link", name="Time zone", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Time zone")
    expect(page.locator(".ts-control")).to_contain_text("Automatic (Europe/Paris)")
    for width in (1280, 360, 430):
        page.set_viewport_size({"width": width, "height": 840})
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.locator("[data-vr-documentation-toggle]").first.press("Enter")
    panel = page.locator("#vr-documentation")
    expect(panel).to_contain_text("Use your teams’ time zone")
    panel.get_by_role("button", name="Close documentation", exact=True).press("Enter")
    pick(field(page, "Display time zone"), "Asia/Tokyo")
    page.get_by_role("button", name="Save", exact=True).press("Enter")
    expect(page.get_by_text("Time zone saved.", exact=True)).to_be_visible()
    page.goto("/")
    expect(page.locator(".vr-dateline")).to_contain_text("JST")
    account.press("Enter")
    page.get_by_role("link", name="Time zone", exact=True).press("Enter")
    pick(field(page, "Display time zone"), "auto")
    page.get_by_role("button", name="Save", exact=True).press("Enter")
    expect(page.locator(".ts-control")).to_contain_text("Automatic (Europe/Paris)")
    assert not page.console_errors
