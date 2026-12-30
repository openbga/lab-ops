"""A portal account reads its pages in Arabic, right to left, and returns to English."""

import secrets

import pytest
from helpers import make_user, open_staff_menu, sign_in
from playwright.sync_api import Locator, Page, expect

from clients.models import Client, ClientContact

pytestmark = pytest.mark.django_db(transaction=True)


def open_language(page: Page, account: str, language_label: str):
    page.get_by_role("button", name=account, exact=True).press("Enter")
    page.get_by_role("link", name=language_label, exact=True).press("Enter")


def expect_phone_order(number: Locator):
    # Arabic-Indic groups can reverse even when the computed direction is ltr.
    # Check the actual positions of the characters in this single-line number.
    expect(number).to_be_visible()
    positions = number.evaluate(
        """el => {
            const nodes = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            const range = document.createRange();
            const left = [];
            while (nodes.nextNode()) {
                const text = nodes.currentNode;
                for (let i = 0; i < text.length; i++) {
                    range.setStart(text, i);
                    range.setEnd(text, i + 1);
                    left.push(range.getBoundingClientRect().left);
                }
            }
            return left;
        }"""
    )
    assert positions and positions == sorted(positions)


def test_interface_language(page: Page):
    password = secrets.token_urlsafe(18)
    clinic = Client.objects.create(name="Synthetic Harbor Clinic", account_number="SYNHBR")
    ClientContact.objects.create(client=clinic, name="Synthetic Reception", phone="+١ ٢٠٢ ٥٥٥ ٠١٠١")
    make_user("local-clinic", password, client=clinic)
    sign_in(page, "local-clinic", password)
    html = page.locator("html")
    expect(html).to_have_attribute("lang", "en")

    open_language(page, "E2E local-clinic", "Language")
    expect(page.get_by_role("heading", level=1)).to_have_text("Language")
    page.get_by_role("radio", name="العربيّة", exact=True).check()
    page.get_by_role("button", name="Save", exact=True).press("Enter")

    expect(html).to_have_attribute("dir", "rtl")
    expect(html).to_have_attribute("lang", "ar")
    expect(page.get_by_text("تم حفظ اللغة.", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", level=1)).to_have_text("اللغة")
    expect(page.get_by_role("radio", name="العربيّة", exact=True)).to_be_checked()
    portal = page.get_by_role("navigation", name="البوابة", exact=True)
    expect(portal.get_by_role("link", name="الرئيسية", exact=True)).to_be_visible()
    for width in (1280, 360, 430):
        page.set_viewport_size({"width": width, "height": 840})
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            expect(html).to_have_attribute("data-bs-theme", theme)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # Mirrored: the brand at the right edge, the page's start, at desktop width.
    page.set_viewport_size({"width": 1280, "height": 840})
    brand = page.locator(".vr-topbar .vr-brand, .vr-topbar a").first.bounding_box()
    assert brand["x"] > 640

    theme = page.locator("[data-vr-theme-button]")
    theme.press("Enter")
    page.get_by_role("button", name="داكن", exact=True).press("Enter")
    expect(theme).to_have_attribute("aria-label", "السمة: داكن")
    expect(html).to_have_attribute("data-bs-theme", "dark")

    page.locator("[data-vr-documentation-toggle]").first.press("Enter")
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_contain_text("Choose one of ten interface languages")
    page.keyboard.press("Escape")

    portal.get_by_role("link", name="الرئيسية", exact=True).press("Enter")
    queue = page.get_by_role("region", name="التذاكر المفتوحة", exact=True)
    expect(queue.get_by_text("لا توجد تذاكر مفتوحة", exact=True)).to_be_visible()
    call = page.get_by_role("link", name="+١ ٢٠٢ ٥٥٥ ٠١٠١")
    expect(call).to_have_attribute("href", "tel:+١٢٠٢٥٥٥٠١٠١")
    for width in (1280, 360):
        page.set_viewport_size({"width": width, "height": 840})
        expect_phone_order(call)
        expect(queue.get_by_role("link", name="كل التذاكر المفتوحة")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1280, "height": 840})

    open_language(page, "E2E local-clinic", "اللغة")
    page.get_by_role("radio", name="English", exact=True).check()
    page.get_by_role("button", name="حفظ", exact=True).press("Enter")
    expect(html).to_have_attribute("dir", "ltr")
    expect(page.get_by_text("Language saved.", exact=True)).to_be_visible()
    expect(theme).to_have_attribute("aria-label", "Theme: Dark")
    assert not page.console_errors


def test_long_ticket_subjects_fit_beside_translated_statuses(page: Page, demo):
    sign_in(page, "demo_client_water", demo.password)
    page.goto("/account/language/")
    page.get_by_role("radio", name="français", exact=True).check()
    page.get_by_role("button", name="Save", exact=True).press("Enter")
    expect(page.locator("html")).to_have_attribute("lang", "fr")
    page.set_viewport_size({"width": 768, "height": 1024})
    page.goto("/portal/")
    queue = page.get_by_role("region", name="Tickets ouverts", exact=True)
    expect(queue.get_by_text("Au laboratoire", exact=True).first).to_be_visible()
    expect(
        queue.get_by_text("Two samples on COC-TEST-000021 without a collection time")
    ).to_be_visible()
    assert queue.locator(".vr-table-wrap").evaluate("el => el.scrollWidth <= el.clientWidth")


def test_staff_shell_right_to_left(page: Page):
    password = secrets.token_urlsafe(18)
    Client.objects.create(name="Synthetic Harbor Clinic", phone="+1 202 555 0100")
    make_user("local-reader", password, "technical")
    sign_in(page, "local-reader", password)
    page.set_viewport_size({"width": 1366, "height": 840})
    open_language(page, "E2E local-reader", "Language")
    page.get_by_role("radio", name="اردو", exact=True).check()
    page.get_by_role("button", name="Save", exact=True).press("Enter")
    html = page.locator("html")
    expect(html).to_have_attribute("dir", "rtl")
    expect(page.get_by_text("زبان محفوظ ہو گئی۔", exact=True)).to_be_visible()

    # The menu starts at the right edge of its button when there is room.
    page.set_viewport_size({"width": 1920, "height": 840})
    nav = open_staff_menu(page)
    trigger = page.locator("button.vr-menu-opener")
    right = "el => el.getBoundingClientRect().right"
    assert nav.evaluate(right) == pytest.approx(trigger.evaluate(right), abs=1)

    # Read the columns from the right. The toggle keeps the selected language.
    page.set_viewport_size({"width": 1366, "height": 840})
    assert (
        nav.locator("#vr-nav-home").bounding_box()["x"]
        > nav.locator("#vr-nav-desk").bounding_box()["x"]
    )
    toggle = page.locator("[data-vr-nav-toggle]")
    expect(toggle).to_have_attribute("aria-label", "مینو سمیٹیں")
    toggle.press("Enter")
    expect(toggle).to_have_attribute("aria-label", "مینو کھولیں")
    toggle.press("Enter")
    expect(toggle).to_have_attribute("aria-label", "مینو سمیٹیں")

    page.keyboard.press("Escape")
    expect(nav).to_be_hidden()

    # Help opens at the left, the page's end, and the page makes room for it there.
    page.locator("[data-vr-documentation-toggle]").first.press("Enter")
    panel = page.locator("#vr-documentation")
    expect(panel).to_be_visible()
    assert panel.bounding_box()["x"] < 4
    main = page.locator("#main").bounding_box()
    assert main["x"] >= panel.bounding_box()["width"] - 4
    page.keyboard.press("Escape")

    for width in (1366, 390):
        page.set_viewport_size({"width": width, "height": 840})
        page.goto("/clients/")
        expect_phone_order(page.get_by_text("+1 202 555 0100", exact=True))
        page.goto("/requests/")
        expect(html).to_have_attribute("dir", "rtl")
        queues = page.get_by_role("navigation", name="ٹکٹ کی قطاریں", exact=True)
        views = queues.get_by_role("button", name="ویوز", exact=True)
        if width >= 1200:
            expect(views).to_be_hidden()
            expect(queues).to_be_visible()
            assert queues.bounding_box()["x"] >= page.locator("#main").bounding_box()["width"] - 1
            assert queues.evaluate("el => el.scrollWidth <= el.clientWidth")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            continue
        views.press("Enter")
        options = queues.get_by_role("list")
        expect(options).to_be_in_viewport(ratio=1)
        assert options.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.keyboard.press("Escape")
        expect(views).to_be_focused()
        expect(options).to_be_hidden()
    assert not page.console_errors
