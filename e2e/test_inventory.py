"""Receive, issue and reconcile internal supplies using the synthetic Inventory register.

Pass --screenshots-dir DIR to save the demonstration in both themes at desktop and phone widths.
"""

import re
from decimal import Decimal
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import expect_no_staff_link, field, pick, staff_menu_link
from playwright.sync_api import expect
from test_checklists import action, open_dialog, submit
from test_documentation import help_id, open_help

from accounts.models import User
from inventory import services
from inventory.models import Lot

pytestmark = pytest.mark.django_db(transaction=True)


def open_record(page, label):
    page.get_by_role("link", name=label, exact=True).press("Enter")
    expect(page.get_by_role("heading", name=label, exact=True, level=1)).to_be_visible()


@pytest.fixture
def capture(request, page, view):
    output = request.config.getoption("--screenshots-dir")

    def save(name):
        if output:
            directory = Path(output) / "inventory" / f"{view.viewport['width']}-{view.theme}"
            directory.mkdir(exist_ok=True, parents=True)
            page.evaluate("document.fonts.ready")
            # Keep the phone's fixed action bar at the foot of each screen.
            if view.phone and name in {"issue", "history"}:
                page.locator("#inventory-history-heading").evaluate(
                    "heading => heading.scrollIntoView({block: 'start', behavior: 'instant'})"
                )
            page.screenshot(
                path=directory / f"{name}.png", animations="disabled", full_page=not view.phone
            )

    return save


def test_inventory_demo(page, view, sign_in_as, capture):
    sign_in_as("supervisor")
    page.goto(reverse("inventory:list"))
    expect(page.get_by_role("link", name="Low stock (2)", exact=True)).to_be_visible()
    capture("register")
    open_help(page)
    assert help_id(page) == "inventory-list"
    capture("help")
    page.get_by_role("button", name="Close documentation").press("Enter")
    expect(page.locator("#vr-documentation")).to_be_hidden()
    page.goto(reverse("inventory:list"))
    open_record(page, "GLOVE-M")
    capture("item")
    open_record(page, "GL-042")
    capture("lot")
    dialog = open_dialog(page, action(page, "Issue stock"), "Issue stock")
    field(dialog, "Quantity").fill("7")
    field(dialog, "Reason").fill("Restock the sample receiving desk.")
    submit(dialog, "Issue stock")
    expect(dialog.get_by_text("This exceeds the lot balance.").first).to_be_visible()
    expect(field(dialog, "Quantity")).to_be_focused()
    expect(field(dialog, "Reason")).to_have_value("Restock the sample receiving desk.")
    capture("overdraw")
    field(dialog, "Quantity").fill("2")
    submit(dialog, "Issue stock")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Change -2 · Balance 4 boxes")).to_be_visible()
    capture("issue")

    page.goto(reverse("inventory:list"))
    page.get_by_role("link", name="Low stock (3)", exact=True).click()
    expect(action(page, "GLOVE-M")).to_be_visible()
    capture("low")
    open_record(page, "GLOVE-M")
    open_record(page, "GL-042")
    dialog = open_dialog(page, action(page, "Recount stock"), "Recount stock")
    field(dialog, "Quantity").fill("5")
    field(dialog, "Reason").fill("One unopened box was still on the top shelf.")
    capture("count")
    submit(dialog, "Recount stock")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Change 1 · Balance 5 boxes")).to_be_visible()
    capture("history")

    page.goto(reverse("inventory:list"))
    open_record(page, "LABEL-01")
    capture("labels")
    open_record(page, "LB-108")
    expect(page.get_by_role("button", name="Issue stock")).to_be_disabled()
    expect(page.get_by_text(re.compile("This lot has expired"))).to_be_visible()
    capture("expired")

    page.goto(reverse("inventory:list"))
    page.get_by_role("link", name="Out of stock (1)", exact=True).click()
    open_record(page, "WIPES-01")
    dialog = open_dialog(page, action(page, "Receive lot"), "Receive lot")
    field(dialog, "Lot number").fill("WP-031")
    field(dialog, "Storage location").fill("Store A · Shelf 3")
    field(dialog, "Quantity").fill("12")
    capture("delivery")
    submit(dialog, "Receive lot")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Change 12 · Balance 12 packs")).to_be_visible()
    capture("received")
    page.goto(reverse("inventory:list"))
    expect(page.get_by_role("link", name="Out of stock (0)", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Low stock (1)", exact=True)).to_be_visible()


def test_admin_can_pause_inventory_and_keep_the_lots(page, sign_in_as):
    sign_in_as("admin")
    register = reverse("inventory:list")
    lot = Lot.objects.get(number="GL-042")
    record = reverse("inventory:lot", args=[lot.pk])
    overview = reverse("locations:overview")
    page.goto(overview)
    staff_menu_link(page, "Inventory")
    menu = page.locator("#vr-nav")
    expect(menu.get_by_text("Reviews and resources", exact=True)).to_be_visible()
    # A saved shortcut must respect the module switch on every load.
    pin = menu.locator('.vr-nav-section [data-vr-destination="inventory"]').get_by_role("button")
    with page.expect_response("**/preferences/") as saved:
        pin.press("Space")
    assert saved.value.ok
    expect(pin).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    favorite = page.locator(".vr-favorites").get_by_role(
        "link", name="Inventory", exact=True, include_hidden=True
    )
    expect(favorite.first).to_be_attached()
    modules = page.get_by_role("region", name=re.compile("^Optional modules"))
    for command, reason in [
        ("Turn off", "Pause stock entry while reviewing the register."),
        ("Turn on", "Resume stock entry after the review."),
    ]:
        modules.get_by_role("link", name=f"{command} Inventory").click()
        dialog = page.locator("#vr-form-dialog")
        field(dialog, "Reason").fill(reason)
        dialog.get_by_role("button", name=re.compile(f"^{command}")).click()
        expect(dialog).to_be_hidden()
        expect(page.get_by_role("region", name="Recent changes")).to_contain_text(reason)
        if command == "Turn off":
            expect_no_staff_link(page, "Inventory")
            expect(favorite).to_have_count(0)
            assert page.goto(register).status == 404
            assert page.goto(record).status == 404
            page.goto(overview)
    expect(favorite.first).to_be_attached()
    link = staff_menu_link(page, "Inventory")
    expect(pin).to_have_attribute("aria-pressed", "true")
    link.press("Enter")
    open_record(page, "GLOVE-M")
    open_record(page, "GL-042")
    expect(page.get_by_text("Change -4 · Balance 6 boxes")).to_be_visible()


def test_new_item_and_deliveries(page, view, sign_in_as):
    sign_in_as("admin")
    page.goto(reverse("inventory:list"))
    dialog = open_dialog(page, action(page, "New item"), "New item")
    pick(field(dialog, "Performing laboratory"), index=1)
    field(dialog, "Item code").fill("LABEL-20")
    field(dialog, "Name").fill("Label tape")
    field(dialog, "Unit").fill("m")
    field(dialog, "Minimum").fill("2.5")
    submit(dialog, "New item")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("No lots received")).to_be_visible()
    dialog = open_dialog(page, action(page, "Receive lot"), "Receive lot")
    field(dialog, "Lot number").fill("TAPE-1")
    field(dialog, "Storage location").fill("Shelf 6")
    field(dialog, "Quantity").fill("1.25")
    submit(dialog, "Receive lot")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Change 1.25 · Balance 1.25 m")).to_be_visible()
    dialog = open_dialog(page, action(page, "Receive stock"), "Receive stock")
    field(dialog, "Quantity").fill("2.125")
    submit(dialog, "Receive stock")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Change 2.125 · Balance 3.375 m")).to_be_visible()
    assert Lot.objects.get(number="TAPE-1").balance == Decimal("3.375")


def test_long_identifiers_and_units_in_arabic(page, sign_in_as):
    sign_in_as("supervisor")
    actor = User.objects.get(username="demo_supervisor")
    laboratory = Lot.objects.get(number="GL-042").item.laboratory
    item = services.create_item(
        actor=actor, laboratory=laboratory, code="C" * 64, name="N" * 160, unit="U" * 60
    )
    lot = services.receive_lot(
        actor=actor, item_id=item.pk, number="L" * 64, location="S" * 160, quantity=1
    )
    page.goto(reverse("account-language"))
    page.locator('input[value="ar"]').check()
    page.get_by_role("button", name="Save", exact=True).press("Enter")
    expect(page.locator("html")).to_have_attribute("dir", "rtl")
    for width in (360, 430, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        for route, args in (
            ("list", []),
            ("item", [item.pk]),
            ("lot", [lot.pk]),
            ("issue", [lot.pk]),
        ):
            page.goto(reverse(f"inventory:{route}", args=args))
            expect(page.locator("html")).to_have_attribute("dir", "rtl")
            if route == "issue":
                dialog = page.locator("#vr-form-dialog")
                expect(dialog).to_be_visible()
                amount = dialog.locator("input[name=quantity]")
                expect(amount).to_be_visible()
                assert amount.bounding_box()["width"] >= 100
                assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth")
            page.evaluate("document.fonts.ready")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                route,
                width,
            )


def test_edit_stock_details(page, view, sign_in_as):
    sign_in_as("supervisor")
    page.goto(reverse("inventory:list"))
    open_record(page, "GLOVE-M")
    dialog = open_dialog(page, action(page, "Edit item"), "Save changes")
    field(dialog, "Minimum").fill("6")
    field(dialog, "Reason").fill("Increased the reserve by two boxes.")
    submit(dialog, "Save changes")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Increased the reserve by two boxes.")).to_be_visible()
    expect(page.locator("main").get_by_text("Low stock", exact=True)).to_be_visible()
    open_record(page, "GL-042")
    dialog = open_dialog(page, action(page, "Edit lot"), "Save changes")
    field(dialog, "Storage location").fill("Store B")
    field(dialog, "Reason").fill("Moved the stock to Store B.")
    submit(dialog, "Save changes")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Moved the stock to Store B.")).to_be_visible()
    expect(page.locator(".vr-history-changes del")).to_have_text("Store A · Shelf 2")
