"""Reach each row's form and return to the row with the keyboard."""

from urllib.parse import urljoin

import pytest
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import expect
from test_audit_programme import dialog_of, user, written_programme

from internal_audits import programme_services as ps

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("action", ["Edit", "Remove"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_item_dialog_returns_keyboard_focus_to_its_row(page, demo, theme, action):
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(color_scheme=theme)
    programme = written_programme(approved=True)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("internal_audits:programme-detail", args=[programme.pk]))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
    row = page.locator("#item-2")
    menu = row.get_by_role("button", name="Actions")
    menu.focus()
    menu.press("Enter")
    link = row.get_by_role("link", name=f"{action} item 2", exact=True)
    expect(link).to_be_visible()
    menu.press("ArrowDown")
    if action == "Remove":
        page.keyboard.press("ArrowDown")
    expect(link).to_be_focused()
    link.press("Enter")
    dialog = dialog_of(page)
    item = programme.items.get(number=2)
    target = reverse(
        f"internal_audits:programme-item-{action.lower()}", args=[programme.pk, item.pk]
    )
    expect(dialog.locator("form[method=post]")).to_have_attribute(
        "action", urljoin(page.url, target)
    )
    expect(dialog.locator(":focus")).to_have_count(1)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.wait_for_function(
        "() => !document.body.classList.contains('modal-open') && "
        "!document.querySelector('.modal-backdrop')"
    )
    # A menu may stay open and restore the link, or close and restore its toggle.
    focused = row.locator(":focus")
    expect(focused).to_be_visible()
    assert focused.get_attribute("href") == target or menu.evaluate(
        "button => button === document.activeElement"
    )


def test_programme_list_wraps_a_maximum_length_title(page, demo, view):
    programme = written_programme()
    title = "P" * 160
    ps.update_programme(
        actor=user("demo_supervisor"),
        programme=programme,
        expected_revision=programme.revision,
        title=title,
        period_from=programme.period_from,
        period_to=programme.period_to,
        approach=programme.approach,
        reason="Align the programme with the new scope.",
    )
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("internal_audits:programme-list"))
    cell = page.get_by_text(title, exact=True)
    expect(cell).to_be_visible()
    bounds = cell.bounding_box()
    assert bounds["x"] + bounds["width"] <= view.viewport["width"] + 1
    assert page.evaluate("document.scrollingElement.scrollWidth") <= view.viewport["width"]


@pytest.mark.browser_context_args(java_script_enabled=False)
@pytest.mark.parametrize("action", ["Edit", "Remove"])
def test_row_actions_reach_the_full_page_form_without_scripts(page, demo, action):
    programme = written_programme(approved=True)
    sign_in(page, "demo_supervisor", demo.password)
    detail = reverse("internal_audits:programme-detail", args=[programme.pk])
    item = programme.items.get(number=2)
    target = reverse(
        f"internal_audits:programme-item-{action.lower()}", args=[programme.pk, item.pk]
    )
    page.goto(target)
    expect(page.get_by_role("heading", name=f"{action} item 2")).to_be_visible()
    page.goto(detail)
    row = page.locator("#item-2")
    link = row.get_by_role("link", name=f"{action} item 2", exact=True)
    if not link.is_visible():
        row.get_by_role("button", name="Actions").click()
    assert link.is_visible(), (
        f"{action} item 2 remains hidden after opening Actions without JavaScript"
    )
    link.click()
    expect(page.get_by_role("heading", name=f"{action} item 2")).to_be_visible()
