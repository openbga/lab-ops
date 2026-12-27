"""The staff menu and navigation inside one destination (UI standards section 3)."""

import re

import pytest
from helpers import contrast_failures, contrast_ratio, open_staff_menu, theme_samples
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)


def assert_ring(link, surface):
    link.focus()
    link.press("Tab")
    link.page.keyboard.press("Shift+Tab")
    expect(link).to_be_focused()
    expect(link).to_have_css("outline-style", "solid")
    expect(link).to_have_css("outline-width", "2px")
    ring = link.evaluate("el => getComputedStyle(el).outlineColor")
    ground = surface.evaluate("el => getComputedStyle(el).backgroundColor")
    assert contrast_ratio(*[list(map(int, re.findall(r"\d+", s))) for s in [ring, ground]]) >= 3


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_section_column_and_sheet_follow_the_record(page, sign_in_as, scheme):
    from clients.models import Client

    page.emulate_media(color_scheme=scheme)
    sign_in_as("admin")
    page.set_viewport_size({"width": 1200, "height": 720})
    clinic = Client.objects.get(account_number="EXCLIN")
    page.goto(f"/clients/{clinic.pk}/")
    primary = page.locator("#vr-nav")
    column = page.get_by_role("navigation", name="On this page")
    opener = page.get_by_role("button", name="On this page", exact=True)
    main = page.get_by_role("main")
    current = column.locator('[aria-current="location"]')
    expect(opener).to_be_hidden()
    expect(current).to_have_text("Organization")
    assert not contrast_failures(theme_samples(page))
    open_staff_menu(page)
    primary.locator('[data-vr-section="clients"]').hover()
    samples = theme_samples(page)
    assert "selected section text" in samples["pairs"]
    assert not contrast_failures(samples)
    assert_ring(primary.get_by_role("link", name="Client organizations"), primary)

    for toggle in ("Collapse menu", "Expand menu"):
        assert column.bounding_box()["x"] < main.bounding_box()["x"]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(column.get_by_role("link", name="Organization")).to_be_visible()
        primary.get_by_role("button", name=toggle).press("Enter")

    page.keyboard.press("Escape")
    expect(primary).to_be_hidden()
    assert_ring(column.get_by_role("link", name="Organization"), page.locator(".vr-shell"))
    top = column.bounding_box()["y"]
    column.get_by_role("link", name=re.compile("^Contacts")).press("Enter")
    expect(page.locator("#contacts-heading")).to_be_focused()
    expect(current).to_contain_text("Contacts")
    assert column.bounding_box()["y"] == top
    page.locator("#sites-heading").evaluate("h => h.scrollIntoView()")
    expect(current).to_contain_text("Sites")
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(current).to_have_text("History")
    page.evaluate("window.scrollTo(0, 0)")
    expect(current).to_have_text("Organization")
    page.emulate_media(media="print")
    expect(column).to_be_hidden()
    expect(primary).to_be_hidden()
    page.emulate_media(media="screen")

    for width in [1199, 430, 360]:
        page.set_viewport_size({"width": width, "height": 720})
        expect(column).to_be_hidden()
        if width < 576:
            page.get_by_role("navigation", name="Quick actions").get_by_role(
                "button", name="Menu"
            ).press("Enter")
            expect(page.locator("#vr-nav")).to_be_focused()
            failures = contrast_failures(theme_samples(page))
            assert not failures, failures
            page.keyboard.press("Escape")
            expect(page.locator("#vr-nav")).to_be_hidden()
        opener.press("Enter")
        expect(page.get_by_role("dialog", name="On this page")).to_be_focused()
        expect(column).to_be_visible()
        assert not contrast_failures(theme_samples(page))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        column.get_by_role("link", name=re.compile("^Sites")).press("Enter")
        expect(column).to_be_hidden()
        expect(page.locator("#sites-heading")).to_be_focused()
        expect(page.locator("#sites-heading")).to_be_in_viewport()
        expect(page).to_have_url(re.compile("#sites-heading$"))
        expect(opener).to_have_attribute("aria-expanded", "false")
        page.evaluate("window.scrollTo(0, 0)")

    # A responsive sheet must release its backdrop and focus trap on becoming a column.
    opener.press("Enter")
    expect(page.get_by_role("dialog", name="On this page")).to_be_focused()
    page.set_viewport_size({"width": 1200, "height": 720})
    expect(page.locator(".offcanvas-backdrop")).to_have_count(0)
    expect(column).to_be_visible()
    expect(opener).to_be_hidden()
    assert not page.console_errors
