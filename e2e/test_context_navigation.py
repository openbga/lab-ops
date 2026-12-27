"""The staff menu and navigation inside one destination (UI standards section 3)."""

import re

import pytest
from helpers import contrast_failures, contrast_ratio, open_staff_menu, theme_samples
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)


def assert_ring(link, surface):
    link.focus()
    # macOS WebKit uses Option+Tab to include links in keyboard navigation.
    browser = link.page.context.browser
    mac_webkit = browser.browser_type.name == "webkit" and link.page.evaluate(
        "navigator.platform.startsWith('Mac')"
    )
    tab = "Alt+Tab" if mac_webkit else "Tab"
    link.press(tab)
    link.page.keyboard.press("Shift+" + tab)
    expect(link).to_be_focused()
    expect(link).to_have_css("outline-style", "solid")
    expect(link).to_have_css("outline-width", "2px")
    ring = link.evaluate("el => getComputedStyle(el).outlineColor")
    ground = surface.evaluate("el => getComputedStyle(el).backgroundColor")
    assert contrast_ratio(*[list(map(int, re.findall(r"\d+", s))) for s in [ring, ground]]) >= 3


def assert_full_width(page, content):
    main = page.get_by_role("main")
    width = page.evaluate("document.documentElement.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    assert main.bounding_box()["width"] == pytest.approx(width, abs=1)
    box = content.bounding_box()
    assert 0 <= box["x"] <= 24
    assert box["x"] + box["width"] == pytest.approx(width - box["x"], abs=1)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_section_links_follow_the_record_and_leave_the_page_full_width(page, sign_in_as, scheme):
    from clients.models import Client

    page.emulate_media(color_scheme=scheme)
    sign_in_as("admin")
    page.set_viewport_size({"width": 1200, "height": 720})
    clinic = Client.objects.get(account_number="EXCLIN")
    page.goto(f"/clients/{clinic.pk}/")
    primary = page.locator("#vr-nav")
    sheet = page.locator("#vr-context")
    links = page.get_by_role("navigation", name="On this page")
    opener = page.get_by_role("button", name="On this page", exact=True)
    header = page.locator("main .vr-page-header")
    current = sheet.locator('[aria-current="location"]')
    expect(opener).to_be_visible()
    expect(sheet).to_be_hidden()
    expect(current).to_have_text("Organization")
    assert_full_width(page, header)
    assert not contrast_failures(theme_samples(page))
    page_width = header.bounding_box()["width"]
    open_staff_menu(page)
    primary.locator('[data-vr-section="clients"]').hover()
    samples = theme_samples(page)
    assert "selected section text" in samples["pairs"]
    assert not contrast_failures(samples)
    assert_ring(primary.get_by_role("link", name="Client organizations"), primary)
    for toggle in ("Collapse menu", "Expand menu"):
        expect(sheet).to_be_hidden()
        primary.get_by_role("button", name=toggle).press("Enter")
        assert header.bounding_box()["width"] == page_width

    page.keyboard.press("Escape")
    expect(primary).to_be_hidden()
    opener.press("Enter")
    expect(sheet).to_be_focused()
    expect(links).to_be_visible()
    assert_ring(links.get_by_role("link", name="Organization"), sheet)
    links.get_by_role("link", name=re.compile("^Contacts")).press("Enter")
    expect(sheet).to_be_hidden()
    expect(page.locator("#contacts-heading")).to_be_focused()
    expect(current).to_contain_text("Contacts")
    page.locator("#sites-heading").evaluate("h => h.scrollIntoView()")
    expect(current).to_contain_text("Sites")
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(current).to_have_text("History")
    page.evaluate("window.scrollTo(0, 0)")
    expect(current).to_have_text("Organization")
    page.emulate_media(media="print")
    expect(sheet).to_be_hidden()
    expect(opener).to_be_hidden()
    expect(primary).to_be_hidden()
    page.emulate_media(media="screen")

    for width in [2560, 1920, 1199, 430, 360]:
        page.set_viewport_size({"width": width, "height": 720})
        expect(sheet).to_be_hidden()
        assert_full_width(page, header)
        if width < 576:
            page.get_by_role("navigation", name="Quick actions").get_by_role(
                "button", name="Menu"
            ).press("Enter")
            expect(primary).to_be_focused()
            failures = contrast_failures(theme_samples(page))
            assert not failures, failures
            page.keyboard.press("Escape")
            expect(primary).to_be_hidden()
        opener.press("Enter")
        expect(page.get_by_role("dialog", name="On this page")).to_be_focused()
        expect(links).to_be_visible()
        samples = theme_samples(page)
        assert "current context" in samples["pairs"]
        assert not contrast_failures(samples)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        links.get_by_role("link", name=re.compile("^Sites")).press("Enter")
        expect(sheet).to_be_hidden()
        expect(page.locator("#sites-heading")).to_be_focused()
        expect(page.locator("#sites-heading")).to_be_in_viewport()
        expect(page).to_have_url(re.compile("#sites-heading$"))
        expect(opener).to_have_attribute("aria-expanded", "false")
        page.evaluate("window.scrollTo(0, 0)")

    # The same sheet stays open on resize, then releases the backdrop and keyboard.
    opener.press("Enter")
    expect(sheet).to_be_focused()
    page.set_viewport_size({"width": 1200, "height": 720})
    expect(links).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(".offcanvas-backdrop")).to_have_count(0)
    expect(sheet).to_be_hidden()
    expect(opener).to_be_focused()
    assert not page.console_errors


def test_staff_pages_fill_wide_displays(page, sign_in_as):
    sign_in_as("admin")
    for path, selector in (
        ("/", "main .vr-page-header"),
        ("/requests/?view=all", "#ticket-list"),
        ("/clients/", "main .vr-table-card"),
    ):
        page.goto(path)
        for width in (1200, 1920, 2560):
            page.set_viewport_size({"width": width, "height": 900})
            assert_full_width(page, page.locator(selector).first)
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_sections_and_views_work_without_script(page, sign_in_as):
    from clients.models import Client

    sign_in_as("admin")
    clinic = Client.objects.get(account_number="EXCLIN")
    for width in (1920, 360):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"/clients/{clinic.pk}/")
        sheet = page.locator("#vr-context")
        expect(sheet).to_be_hidden()
        page.get_by_role("link", name="On this page", exact=True).press("Enter")
        expect(sheet).to_be_visible()
        sheet.get_by_role("link", name="Close navigation").press("Enter")
        expect(sheet).to_be_hidden()
        page.get_by_role("link", name="On this page", exact=True).click()
        sheet.get_by_role("link", name=re.compile("^Contacts")).click()
        expect(sheet).to_be_hidden()
        expect(page.locator("#contacts-heading")).to_be_in_viewport()
        page.goto("/requests/")
        queues = page.get_by_role("navigation", name="Queues", exact=True)
        picker = queues.locator(".vr-view-menu")
        expect(picker).to_be_hidden()
        queues.get_by_role("link", name="Views").press("Enter")
        expect(picker).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        queues.get_by_role("link", name="Close navigation").press("Enter")
        expect(picker).to_be_hidden()
        queues.get_by_role("link", name="Views").click()
        picker.get_by_role("link", name=re.compile("^All tickets ")).click()
        expect(page.get_by_role("heading", level=1)).to_have_text("All tickets")
        # With script the same form opens in a resizable dialog.
        page.goto("/requests/new/")
        assert_full_width(page, page.locator("main form.vr-form"))
    assert not page.console_errors
