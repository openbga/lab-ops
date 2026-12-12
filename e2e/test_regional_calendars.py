"""Set up a regional clock and review the scope and calendar from the setup pages."""

import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

from locations.tests.examples import make_regional_network
from service_levels.models import ServiceTarget

pytestmark = pytest.mark.django_db(transaction=True)


def test_regional_calendar_and_target(page: Page):
    password = secrets.token_urlsafe(18)
    admin = make_user("calendar-manager", password, "admin")
    network = make_regional_network(admin)
    sign_in(page, admin.username, password)
    page.goto(reverse("service_levels:calendar-list"))
    dialog = page.get_by_role("dialog")
    page.get_by_role("link", name="New business calendar").first.press("Enter")
    field(dialog, "Calendar name").fill("Early desk")
    pick(field(dialog, "Time zone"), label="Europe/Berlin")
    field(dialog, "Monday").fill("8-17")
    dialog.get_by_role("button", name="Create calendar").press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Early desk")
    expect(page.get_by_text("Hours and holidays use Europe/Berlin")).to_be_visible()
    page.get_by_role("link", name="Add holiday").press("Enter")
    expect(field(dialog, "Holiday name")).to_be_enabled()
    expect(dialog).to_contain_text("The whole day closes in Europe/Berlin")
    dialog.get_by_role("button", name="Close form").press("Enter")
    expect(dialog).not_to_be_visible()

    page.goto(reverse("service_levels:target-list"))
    page.get_by_role("link", name="New service target").first.press("Enter")
    field(dialog, "Target name").fill("Central service")
    pick(field(dialog, "Performing laboratory"), label="Central laboratory")
    pick(field(dialog, "Region"), label="North")
    pick(field(dialog, "Calendar"), label="Early desk (Europe/Berlin)")
    field(dialog, "Resolution time").fill("4")
    dialog.get_by_role("button", name="Create target").press("Enter")
    link = page.get_by_role("link", name="Central service", exact=True)
    expect(link).to_be_visible()
    saved = ServiceTarget.objects.get()
    assert saved.laboratory == network.laboratories["CENTRAL"]
    assert saved.region == network.regions["NORTH"]
    assert saved.calendar.timezone == "Europe/Berlin"
    row = page.get_by_role("row").filter(has=link)
    for width in (360, 430, 1280):
        page.set_viewport_size({"width": width, "height": 840})
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            expect(row.get_by_text("North", exact=True)).to_be_visible()
            expect(row.get_by_text("Central laboratory", exact=True)).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            link.press("Enter")
            expect(field(dialog, "Target name")).to_be_focused()
            expect(dialog).to_contain_text("Early desk (Europe/Berlin)")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            dialog.get_by_role("button", name="Close form").press("Enter")
            expect(dialog).not_to_be_visible()
            expect(link).to_be_focused()
    page.locator("[data-vr-documentation-toggle]").first.click()
    expect(page.locator("#vr-documentation")).to_contain_text("performing laboratory")
    page.get_by_role("button", name="Close documentation", exact=True).press("Enter")
    expect(link).to_be_visible()
    assert not page.console_errors
