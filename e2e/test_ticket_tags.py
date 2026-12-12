"""Maintain a tag and apply it to a ticket on the keyboard."""

import re

import pytest
from conftest import demo_password
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect

from desk.tagging.models import TicketTag
from desk.tests.test_contract import new_request
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db(transaction=True)


def test_tag_management_and_ticket_dialog(page, view):
    width = (360 if view.theme == "light" else 430) if view.phone else 1280
    page.set_viewport_size({"width": width, "height": 880})
    password = demo_password()
    admin = make_user("tag-admin", password, "admin")
    group = RequestCategory.objects.create(name="Support", key="support")
    category = RequestCategory.objects.create(name="Delivery", key="delivery", parent=group)
    ticket = new_request(admin, category, subject="Confirm delivery")
    new_request(admin, category, subject="Verify pickup")
    sign_in(page, admin.username, password)
    page.goto(reverse("ticket_tags:list"))
    page.get_by_role("link", name="New ticket tag", exact=True).first.press("Enter")
    create = page.get_by_role("dialog", name="New ticket tag")
    expect(field(create, "Name")).to_be_focused()
    field(create, "Name").fill("Courier review")
    create.get_by_role("button", name="Create tag").press("Enter")
    expect(page.get_by_role("heading", name="Courier review", level=1)).to_be_visible()
    page.get_by_role("link", name="Edit ticket tag").press("Enter")
    edit = page.get_by_role("dialog", name="Edit ticket tag")
    field(edit, "Name").fill("Courier route")
    edit.get_by_role("button", name="Save changes").press("Enter")
    expect(field(edit, "Reason")).to_be_focused()
    expect(field(edit, "Name")).to_have_value("Courier route")
    field(edit, "Reason").fill("Clarify which queue to use.")
    edit.get_by_role("button", name="Save changes").press("Enter")
    expect(page.get_by_role("heading", name="Courier route", level=1)).to_be_visible()
    expect(page.get_by_text("Clarify which queue to use.")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    page.get_by_role("link", name="Edit tags", exact=True).press("Enter")
    dialog = page.get_by_role("dialog", name="Edit tags")
    select = dialog.get_by_role("combobox", name="Tags")
    expect(select).to_be_focused()
    select.press_sequentially("Courier route")
    expect(dialog.get_by_role("option", name="Courier route")).to_be_visible()
    select.press("Enter")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    expect(dialog.locator(".ts-control")).to_contain_text("Courier route")
    field(dialog, "Reason").fill("Check the route.")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Tags saved.", exact=True)).to_be_visible()
    expect(page.locator(".vr-facts dd").filter(has_text="Courier route")).to_be_visible()

    tag = TicketTag.objects.get(name="Courier route")
    page.goto(reverse("ticket_tags:detail", args=[tag.pk]))
    page.get_by_role("link", name="Retire ticket tag").press("Enter")
    retire = page.get_by_role("dialog", name="Retire ticket tag")
    field(retire, "Reason").fill("End the special queue.")
    retire.get_by_role("button", name="Retire ticket tag").press("Enter")
    expect(page.get_by_role("button", name="Edit ticket tag")).to_be_disabled()
    page.goto(reverse("desk:request-list", query={"view": "all"}))
    if view.phone:
        page.get_by_role("button", name=re.compile("^Filter and sort")).press("Enter")
        expect(page.get_by_role("dialog", name="Filter and sort")).to_be_focused()
    toolbar = page.get_by_role("search", name="Filter tickets")
    more = toolbar.get_by_role("button", name="More filters")
    more.press("Enter")
    expect(more).to_have_attribute("aria-expanded", "true")
    pick(toolbar.get_by_role("combobox", name="Tag", exact=True), label="Courier route (retired)")
    toolbar.get_by_role("button", name="Apply", exact=True).press("Enter")
    expect(page.locator("#ticket-list .vr-row-link")).to_have_text([ticket.number])
    expect(page.get_by_role("link", name=ticket.number, exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not page.console_errors
