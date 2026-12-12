"""Configure reusable ticket messages with the keyboard on desktop and phone."""

import re

import pytest
from conftest import demo_password
from django.urls import reverse
from helpers import field, make_user, sign_in
from playwright.sync_api import expect

from desk.reply_templates.models import ReplyTemplate

pytestmark = pytest.mark.django_db(transaction=True)


def test_configure_preview_and_retire_reply_template(page, view):
    page.set_viewport_size(
        {"width": (360 if view.theme == "light" else 430) if view.phone else 1280, "height": 880}
    )
    password = demo_password()
    admin = make_user("desk-setup-admin", password, "admin")
    sign_in(page, admin.username, password)
    page.goto(reverse("reply_templates:list"))
    expect(page.get_by_role("heading", name="Reply templates", level=1, exact=True)).to_be_visible()
    expect(page.get_by_text("No reply templates yet", exact=True)).to_be_visible()
    page.get_by_role("link", name="New reply template", exact=True).first.press("Enter")
    create = page.get_by_role("dialog", name="New reply template")
    name = field(create, "Name")
    wording = field(create, "Template text")
    expect(name).to_be_focused()
    name.fill("Pickup update")
    wording.fill("We will follow up with {customer}.")
    create.get_by_role("button", name="Preview template").press("Enter")
    expect(wording).to_have_attribute("aria-invalid", "true")
    expect(wording).to_be_focused()
    expect(wording).to_have_value("We will follow up with {customer}.")
    original = "We will follow up with {client_name} about {ticket_number}."
    wording.fill(original)
    create.get_by_role("button", name="Preview template").press("Enter")
    expect(
        create.get_by_text("We will follow up with Example Clinic about REQ-000123.")
    ).to_be_visible()
    expect(wording).to_have_value(original)
    expect(wording).to_be_focused()
    assert not ReplyTemplate.objects.exists()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    create.get_by_role("button", name="Create template").press("Enter")
    expect(create).to_be_hidden()
    expect(page.get_by_role("heading", name="Pickup update", exact=True)).to_be_visible()

    page.get_by_role("link", name="Edit reply template").press("Enter")
    edit = page.get_by_role("dialog", name="Edit reply template")
    field(edit, "Template text").fill("We have a pickup update for {ticket_number}.")
    edit.get_by_role("button", name="Save changes").press("Enter")
    reason = field(edit, "Reason")
    expect(reason).to_be_focused()
    expect(reason).to_have_attribute("aria-invalid", "true")
    reason.fill("Clarify the update.")
    edit.get_by_role("button", name="Save changes").press("Enter")
    expect(edit).to_be_hidden()
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Clarify the update.")).to_be_visible()
    history.get_by_text("Revision 1", exact=True).press("Enter")
    expect(history.get_by_text(original, exact=True)).to_be_visible()

    page.get_by_role("link", name="Retire reply template").press("Enter")
    retire = page.get_by_role("dialog", name="Retire reply template")
    expect(retire.get_by_text(re.compile("Retirement permanently removes"))).to_be_visible()
    expect(field(retire, "Reason")).to_be_focused()
    field(retire, "Reason").fill("Replace the catalog entry.")
    retire.get_by_role("button", name="Retire reply template").press("Enter")
    expect(retire).to_be_hidden()
    expect(page.get_by_role("button", name="Edit reply template")).to_be_disabled()
    expect(page.get_by_text("Replace the catalog entry.")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Reply templates"
    ).press("Enter")
    row = page.get_by_role("row", name=re.compile("Pickup update"))
    expect(row.get_by_text("Retired", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if view.phone:
        filter_button = page.get_by_role("button", name="Filter and sort", exact=True)
        filter_button.press("Enter")
        sheet = page.get_by_role("dialog", name="Filter and sort")
        expect(sheet.get_by_role("heading", name="Sort by")).to_be_visible()
        expect(sheet).to_be_focused()
        page.keyboard.press("Escape")
        expect(sheet).to_be_hidden()
        expect(filter_button).to_be_focused()
    assert page.console_errors == []
