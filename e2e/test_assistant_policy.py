"""The administrator's switch, disclosure choices and one registration in Chromium."""

from pathlib import Path

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import Page, expect

from assistants.models import Client, Policy

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator(".vr-table-wrap").evaluate_all(
        "tables => tables.every(table => table.scrollWidth <= table.clientWidth + 1)"
    )
    assert page.console_errors == []


@pytest.mark.confirmation
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", [360, 430, 1280])
def test_change_access_and_register_an_assistant(page: Page, demo, width, theme):
    page.set_viewport_size({"width": width, "height": 860})
    page.emulate_media(color_scheme=theme)
    sign_in(page, "demo_admin", demo.password)
    page.goto(reverse("assistants:settings"))
    main = page.get_by_role("main")
    expect(main).to_contain_text("Assistant access is off")
    expect(main).to_contain_text("No registered assistants")
    fits(page)

    if width == 1280:
        page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
        help_panel = page.get_by_role("dialog", name="Page documentation")
        expect(help_panel.get_by_role("heading", level=2)).to_have_text("Assistant access")
        help_panel.get_by_role("button", name="Close documentation").click()

    page.get_by_role("link", name="Edit assistant access", exact=True).press("Enter")
    edit = page.get_by_role("dialog", name="Edit assistant access")
    expect(field(edit, "Enable assistant access")).to_be_focused()
    for label in ("Enable assistant access", "Technical staff", "Tickets", "Contact details"):
        field(edit, label).press("Space")
        expect(field(edit, label)).to_be_checked()
    field(edit, "End after inactivity").fill("31")
    field(edit, "Reason").fill("Head office review")
    field(edit, "Your password").fill(demo.password)
    save = edit.get_by_role("button", name="Save changes")
    save.press("Enter")
    expect(field(edit, "End after inactivity")).to_be_focused()
    expect(field(edit, "Reason")).to_have_value("Head office review")
    field(edit, "End after inactivity").fill("5")
    fits(page)
    save.press("Enter")
    expect(edit).to_be_hidden()
    expect(main).to_contain_text("No one can connect")
    assert Policy.objects.get().groups == ["tickets"]

    main.get_by_role("link", name="Add assistant").press("Enter")
    add = page.get_by_role("dialog", name="Add assistant")
    expect(field(add, "Assistant name")).to_be_focused()
    field(add, "Assistant name").fill("Example reader")
    field(add, "Client ID").fill("reader-" + "a" * 100)
    field(add, "Return addresses").fill("https://assistant.example/return")
    field(add, "Allow patient information").press("Space")
    field(add, "Reason").fill("Approved reader")
    add.get_by_role("button", name="Save changes").press("Enter")
    expect(field(add, "Agreement statement")).to_be_focused()
    expect(field(add, "Assistant name")).to_have_value("Example reader")
    field(add, "Agreement statement").fill("The written agreement covers patient information.")
    add.get_by_role("button", name="Save changes").press("Enter")
    expect(add).to_be_hidden()
    expect(main).to_contain_text("Statement by")
    assert Client.objects.get().allow_patient
    fits(page)
    if width == 1280:
        spacing = Path(__file__).with_name("panel_spacing.js").read_text()
        assert not page.evaluate(spacing)["problems"]
    link = main.get_by_role("link", name="Example reader")
    link.press("Enter")
    change = page.get_by_role("dialog", name="Edit assistant")
    expect(field(change, "Client ID")).to_be_disabled()
    expect(field(change, "Assistant name")).to_be_focused()
    page.keyboard.press("Escape")
    expect(change).to_be_hidden()
    expect(link).to_be_focused()
