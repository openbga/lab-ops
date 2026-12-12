"""Maintain a reason and change a synthetic ticket across viewport sizes and themes."""

import pytest
from conftest import demo_password
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect

from desk.problem_reasons.models import ProblemReason
from desk.tests.test_contract import new_request
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db(transaction=True)


def test_setup_and_ticket_reason_dialogs(page, view):
    width = (360 if view.theme == "light" else 430) if view.phone else 1280
    page.set_viewport_size({"width": width, "height": 880})
    password = demo_password()
    admin = make_user("reason-admin", password, "admin")
    group = RequestCategory.objects.create(name="Intake", key="intake")
    sample = RequestCategory.objects.create(
        name="Sample problem", key="sample-problem", parent=group
    )
    requisition = RequestCategory.objects.create(
        name="Requisition information", key="requisition-information", parent=group
    )
    ticket = new_request(admin, sample, subject="Confirm reference")
    sign_in(page, admin.username, password)
    listing = reverse("problem_reasons:list")
    page.goto(listing)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    page.get_by_role("link", name="New problem reason", exact=True).first.press("Enter")
    create = page.get_by_role("dialog", name="New problem reason")
    category = create.get_by_role("combobox", name="Ticket category")
    expect(category).to_be_focused()
    pick(category, label=sample.name)
    field(create, "Name").fill("Missing reference")
    create.get_by_role("button", name="Create problem reason").press("Enter")
    expect(page.get_by_role("heading", name="Missing reference", level=1)).to_be_visible()

    page.get_by_role("link", name="Edit problem reason").press("Enter")
    edit = page.get_by_role("dialog", name="Edit problem reason")
    field(edit, "Name").fill("Reference missing")
    edit.get_by_role("button", name="Save changes").press("Enter")
    expect(field(edit, "Reason")).to_be_focused()
    expect(field(edit, "Name")).to_have_value("Reference missing")
    field(edit, "Reason").fill("Clarify the label.")
    edit.get_by_role("button", name="Save changes").press("Enter")
    expect(page.get_by_role("heading", name="Reference missing", level=1)).to_be_visible()
    expect(page.get_by_text("Clarify the label.")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.goto(listing)
    row = page.get_by_role("link", name="Reference missing", exact=True)
    expect(row).to_be_visible()
    assert row.bounding_box()["y"] < 880
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    ticket_url = reverse("desk:request-detail", args=[ticket.pk])
    page.goto(ticket_url)
    trigger = page.get_by_role("link", name="Change problem reason", exact=True)
    if view.phone:
        assert trigger.bounding_box()["height"] >= 44
    trigger.press("Enter")
    reason = page.get_by_role("dialog", name=f"Change problem reason: {ticket.number}")
    select = reason.get_by_role("combobox", name="Problem reason")
    expect(select).to_be_focused()
    pick(select, label="Reference missing")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    reason.get_by_role("button", name="Save changes").press("Enter")
    expect(reason).to_be_hidden()
    expect(page.locator(".vr-facts dd").filter(has_text="Reference missing")).to_be_visible()

    item = ProblemReason.objects.get(name="Reference missing")
    page.goto(reverse("problem_reasons:detail", args=[item.pk]))
    page.get_by_role("link", name="Retire problem reason").press("Enter")
    retire = page.get_by_role("dialog", name="Retire problem reason")
    field(retire, "Reason").fill("Replace the intake label.")
    retire.get_by_role("button", name="Retire problem reason").press("Enter")
    expect(page.get_by_role("button", name="Edit problem reason")).to_be_disabled()

    page.goto(ticket_url)
    expect(page.get_by_text("Reference missing (retired)", exact=False)).to_be_visible()
    page.get_by_role("button", name="More", exact=True).press("Enter")
    page.get_by_role("link", name="Edit category and priority").press("Enter")
    properties = page.get_by_role("dialog", name=f"Edit category and priority: {ticket.number}")
    expect(
        properties.get_by_text("Changing the category clears the saved problem reason.")
    ).to_be_visible()
    pick(properties.get_by_role("combobox", name="Category"), label=requisition.name)
    properties.get_by_role("button", name="Save changes").press("Enter")
    expect(field(properties, "Reason")).to_be_focused()
    field(properties, "Reason").fill("Log it under requisition information.")
    properties.get_by_role("button", name="Save changes").press("Enter")
    expect(properties).to_be_hidden()
    expect(page.get_by_text("No problem reason", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not page.console_errors
