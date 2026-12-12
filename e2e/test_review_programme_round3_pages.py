"""The full-page item actions on a phone when the browser runs without scripts."""

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_audit_programme import written_programme

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.browser_context_args(java_script_enabled=False),
]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_fallback_item_links_fit_and_save_the_correct_row(page, demo, theme):
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(color_scheme=theme)
    programme = written_programme()
    first, second = programme.items.order_by("number")
    sign_in(page, "demo_supervisor", demo.password)
    address = reverse("internal_audits:programme-detail", args=[programme.pk])
    page.goto(address)
    row = page.locator("#item-2")
    for action in ("Edit", "Remove"):
        link = row.get_by_role("link", name=f"{action} item 2", exact=True)
        expect(link).to_have_count(1)
        link.scroll_into_view_if_needed()
        box = link.bounding_box()
        assert min(box["width"], box["height"]) >= 44, (action, box)
        assert page.evaluate("document.scrollingElement.scrollWidth") <= 390
        link.click()
        expect(page.get_by_role("heading", name=f"{action} item 2")).to_be_visible()
        if action == "Edit":
            field(page, "Area").fill("Synthetic night shift")
            field(page, "Reason for the change").fill("Clarify the area covered.")
            page.get_by_role("button", name="Save item", exact=True).click()
        else:
            field(page, "Reason").fill("Moved to the new programme.")
            page.get_by_role("button", name="Remove item", exact=True).click()
        expect(page).to_have_url(page.url.split("/audits/")[0] + address)
    second.refresh_from_db()
    first.refresh_from_db()
    assert second.area == "Synthetic night shift" and second.removed_at is not None
    assert first.removed_at is None


@pytest.mark.xfail(
    strict=True,
    reason="Documented limit (review round 3, finding 4): the Actions toggle is the shared "
    "more_actions dropdown, which needs script on every page that uses it; without script the "
    "Edit item and Remove item links shown beside it do its work.",
)
def test_enabled_row_actions_menu_responds_when_scripts_are_off(page, demo):
    programme = written_programme(approved=True)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("internal_audits:programme-detail", args=[programme.pk]))
    row = page.locator("#item-2")
    expect(row.get_by_role("link", name="Edit item 2", exact=True)).to_be_visible()
    expect(row.get_by_role("link", name="Remove item 2", exact=True)).to_be_visible()
    toggle = row.get_by_role("button", name="Actions")
    if toggle.is_visible() and toggle.is_enabled():
        toggle.press("Enter")
        menu = row.locator(".dropdown-menu")
        assert menu.is_visible(), "The enabled Actions button leaves its menu closed"
