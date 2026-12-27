"""The staff menu and navigation inside one destination (UI standards section 3)."""

import re

import pytest
from helpers import (
    contrast_failures,
    contrast_ratio,
    open_staff_menu,
    resize_navigation,
    theme_samples,
)
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)

DESKTOP_WIDTHS = (1200, 1366, 1920, 2560)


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


def assert_full_width(page, content, *, with_column=False):
    """The header and content use the same gutters and all the space beside any column."""
    column = page.locator("#vr-context")
    if with_column:
        expect(column).to_be_visible()
        expect(column).to_have_css("position", "sticky")
    else:
        expect(column).to_be_hidden()
    expect(content).to_be_visible()
    # Measure a single layout. A grid can finish resizing and release its scrollbar
    # between two separate calls to bounding_box().
    width, scroll, sidebar, main, header, box = content.evaluate(
        """el => {
            const root = document.documentElement;
            const rect = node => node?.getBoundingClientRect().toJSON();
            return [root.clientWidth, root.scrollWidth, rect(document.getElementById("vr-context")),
                    rect(document.querySelector("main")),
                    rect(document.querySelector("main > .vr-page-header")), rect(el)];
        }"""
    )
    start = 0
    if with_column:
        assert sidebar["x"] == pytest.approx(0, abs=1)
        start = sidebar["width"]
    assert scroll <= width
    assert main["x"] == pytest.approx(start, abs=1)
    assert main["width"] == pytest.approx(width - start, abs=1)
    gutter = header["x"] - start
    assert 0 <= gutter <= 24
    assert header["x"] + header["width"] == pytest.approx(width - gutter, abs=1)
    assert box["x"] == pytest.approx(header["x"], abs=1)
    assert box["width"] == pytest.approx(header["width"], abs=1)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_section_links_follow_the_record_and_leave_the_page_full_width(page, sign_in_as, scheme):
    from clients.models import Client

    page.emulate_media(color_scheme=scheme)
    sign_in_as("admin")
    resize_navigation(page, 1200, 720)
    clinic = Client.objects.get(account_number="EXCLIN")
    page.goto(f"/clients/{clinic.pk}/")
    primary = page.locator("#vr-nav")
    context = page.locator("#vr-context")
    links = page.get_by_role("navigation", name="On this page")
    opener = page.get_by_role("button", name="On this page", exact=True)
    header = page.locator("main .vr-page-header")
    record = page.locator("main > .vr-record")
    current = context.locator('[aria-current="location"]')
    for width in DESKTOP_WIDTHS:
        resize_navigation(page, width, 720)
        expect(opener).to_be_hidden()
        expect(links).to_be_visible()
        assert_full_width(page, record, with_column=True)
    resize_navigation(page, 1200, 720)
    expect(current).to_have_text("Organization")
    samples = theme_samples(page)
    assert {"context heading", "current context", "current context fill"} <= samples["pairs"].keys()
    assert not contrast_failures(samples)
    page_width = header.bounding_box()["width"]
    open_staff_menu(page)
    primary.locator('[data-vr-section="clients"]').hover()
    samples = theme_samples(page)
    assert "selected section text" in samples["pairs"]
    assert not contrast_failures(samples)
    assert_ring(primary.get_by_role("link", name="Client organizations"), primary)
    for toggle in ("Collapse menu", "Expand menu"):
        expect(links.get_by_role("link", name="Organization")).to_be_visible()
        primary.get_by_role("button", name=toggle).press("Enter")
        assert header.bounding_box()["width"] == page_width
        assert record.bounding_box()["width"] == page_width

    page.keyboard.press("Escape")
    expect(primary).to_be_hidden()
    assert_ring(links.get_by_role("link", name="Organization"), page.locator(".vr-shell"))
    top = context.bounding_box()["y"]
    links.get_by_role("link", name=re.compile("^Contacts")).press("Enter")
    expect(page.locator("#contacts-heading")).to_be_focused()
    expect(current).to_contain_text("Contacts")
    assert context.bounding_box()["y"] == top
    page.locator("#sites-heading").evaluate("h => h.scrollIntoView()")
    expect(current).to_contain_text("Sites")
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(current).to_have_text("History")
    page.evaluate("window.scrollTo(0, 0)")
    expect(current).to_have_text("Organization")
    page.emulate_media(media="print")
    expect(context).to_be_hidden()
    expect(opener).to_be_hidden()
    expect(primary).to_be_hidden()
    page.emulate_media(media="screen")

    # A breakpoint can hide the focused control before the browser reports the resize.
    current.focus()
    resize_navigation(page, 1199, 720)
    expect(opener).to_be_focused()
    resize_navigation(page, 1200, 720)
    expect(current).to_be_focused()

    for width in (1199, 430, 360):
        resize_navigation(page, width, 720)
        expect(opener).to_be_visible()
        assert_full_width(page, record)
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
        assert_ring(links.get_by_role("link", name="Organization"), context)
        links.get_by_role("link", name=re.compile("^Sites")).press("Enter")
        expect(context).to_be_hidden()
        expect(page.locator("#sites-heading")).to_be_focused()
        expect(page.locator("#sites-heading")).to_be_in_viewport()
        expect(page).to_have_url(re.compile("#sites-heading$"))
        expect(opener).to_have_attribute("aria-expanded", "false")
        page.evaluate("window.scrollTo(0, 0)")

        # The sheet releases its backdrop and focus trap when it becomes a column.
        opener.press("Enter")
        expect(context).to_be_focused()
        expect(page.locator(".offcanvas-backdrop")).to_have_count(1)
        close = context.get_by_role("button", name="Close On this page")
        close.focus()
        expect(close).to_be_focused()
        # Leave room for the scrollbar to return as the sheet releases the page.
        resize_navigation(page, 1366, 720)
        expect(page.locator(".offcanvas-backdrop")).to_have_count(0)
        expect(opener).to_be_hidden()
        expect(page.locator('button[aria-controls="vr-context"]')).to_have_attribute(
            "aria-expanded", "false"
        )
        expect(links).to_be_visible()
        expect(current).to_be_focused()
        assert_full_width(page, record, with_column=True)
        edit = page.get_by_role("link", name="Edit organization", exact=True)
        edit.focus()
        resize_navigation(page, 1199, 720)
        expect(opener).to_be_visible()
        expect(edit).to_be_focused()
    assert not page.console_errors


def test_staff_pages_fill_wide_displays(page, sign_in_as):
    sign_in_as("admin")
    for path, selector, with_column in (
        ("/?dashboard=my-work", "main .vr-dashboard", False),
        ("/?dashboard=desk-oversight", "main .vr-dashboard", True),
        ("/requests/?view=all", "#ticket-list", True),
        ("/clients/", "main .vr-table-card", False),
    ):
        page.goto(path)
        for width in DESKTOP_WIDTHS:
            resize_navigation(page, width, 900)
            assert_full_width(page, page.locator(selector).first, with_column=with_column)
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_sections_and_views_work_without_script(page, sign_in_as):
    from clients.models import Client

    sign_in_as("admin")
    clinic = Client.objects.get(account_number="EXCLIN")
    for width in (1920, 360):
        desktop = width >= 1200
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"/clients/{clinic.pk}/")
        context = page.locator("#vr-context")
        opener = page.get_by_role("link", name="On this page", exact=True)
        assert_full_width(page, page.locator("main > .vr-record"), with_column=desktop)
        if desktop:
            expect(opener).to_be_hidden()
        else:
            opener.press("Enter")
            expect(context).to_be_visible()
            context.get_by_role("link", name="Close navigation").press("Enter")
            expect(context).to_be_hidden()
            opener.click()
        context.get_by_role("link", name=re.compile("^Contacts")).click()
        if desktop:
            expect(context).to_be_visible()
        else:
            expect(context).to_be_hidden()
        expect(page.locator("#contacts-heading")).to_be_in_viewport()
        page.goto("/requests/")
        queues = page.get_by_role("navigation", name="Queues", exact=True)
        views = queues.get_by_role("link", name="Views", exact=True)
        assert_full_width(page, page.locator("#ticket-list"), with_column=desktop)
        if desktop:
            expect(views).to_be_hidden()
        else:
            picker = queues.locator(".vr-view-menu")
            expect(picker).to_be_hidden()
            views.press("Enter")
            expect(picker).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            queues.get_by_role("link", name="Close navigation").press("Enter")
            expect(picker).to_be_hidden()
            views.click()
        queues.get_by_role("link", name=re.compile("^All tickets ")).click()
        expect(page.get_by_role("heading", level=1)).to_have_text("All tickets")
        # With script the same form opens in a resizable dialog.
        page.goto("/requests/new/")
        assert_full_width(page, page.locator("main form.vr-form"))
    assert not page.console_errors
