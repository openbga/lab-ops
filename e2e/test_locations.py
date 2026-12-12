"""A second laboratory, its region and its team, from the starter configuration."""

import pytest
from django.urls import reverse
from helpers import field, pick
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_set_up_regional_team(page: Page, sign_in_as):
    sign_in_as("admin")
    overview = reverse("locations:overview")
    page.goto(overview)
    dialog = page.get_by_role("dialog")
    add = page.get_by_role("link", name="Add region", exact=True).first
    add.focus()
    page.keyboard.press("Enter")
    field(dialog, "Name").fill("Northern")
    pick(field(dialog, "Countries"), ["CA", "US"])
    dialog.get_by_role("button", name="Add region").click()
    expect(page.get_by_role("link", name="Northern")).to_be_visible()
    page.get_by_role("link", name="Add laboratory").click()
    field(dialog, "Name").fill("Harbor laboratory")
    field(dialog, "Short code").fill("HBR")
    pick(field(dialog, "Country"), "CA")
    field(dialog, "State, province or region").fill("Nova Scotia")
    field(dialog, "Serve all regions").uncheck()
    pick(field(dialog, "Selected regions"), label="Northern")
    dialog.get_by_role("button", name="Add laboratory").click()
    expect(page.get_by_role("heading", level=1, name="Harbor laboratory")).to_be_visible()
    page.goto(overview)
    expect(page.get_by_role("link", name="Harbor laboratory")).to_be_visible()
    expect(page.get_by_text("Nova Scotia, Canada", exact=True)).to_be_visible()
    for width in (360, 430, 1280):
        page.set_viewport_size({"width": width, "height": 840})
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.locator("[data-vr-documentation-toggle]").first.click()
    panel = page.locator("#vr-documentation")
    expect(panel).to_contain_text("Select the laboratory's name under Performing laboratories")
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    page.goto("/teams/")
    page.get_by_role("link", name="New team").click()
    field(dialog, "Name").fill("Northern intake")
    pick(field(dialog, "Performing laboratory"), label="Harbor laboratory")
    dialog.get_by_role("button", name="Create team").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Northern intake")
    expect(page.get_by_text("Performing laboratory · Harbor laboratory")).to_be_visible()
    assert not page.console_errors
