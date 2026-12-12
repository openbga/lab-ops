"""Periodic review of controlled documents in the browser, on the demonstration laboratory: a
supervisor finds the documents due for review and sets a review period; an approver signs a review
on a phone in the dark theme; a review that finds a revision needed asks for a note and marks the
document; a staff member without the approving capability reads the panel and has no action.
Synthetic data only."""

import re

import pytest
from conftest import DESKTOP, NARROW
from helpers import LAB_TZ, field, pick, sign_in
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature

pytestmark = pytest.mark.django_db(transaction=True)


def no_sideways_scroll(page: Page, where: str):
    page.wait_for_load_state("networkidle")
    sizes = page.evaluate("() => [document.scrollingElement.scrollWidth, window.innerWidth]")
    assert sizes[0] <= sizes[1], f"{where}: page scrolls sideways ({sizes[0]} > {sizes[1]})"


def open_document(page: Page, number: str):
    page.goto("/documents/")
    page.get_by_role("link", name=number, exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(number)


def review_panel(page: Page):
    return page.get_by_role("region", name="Periodic review")


def action(page: Page, name: str):
    return page.get_by_role("link", name=name, exact=True).first


def today():
    from datetime import datetime

    return datetime.now(LAB_TZ).date()


def test_a_supervisor_finds_documents_due_for_review_and_sets_a_review_period(page: Page, demo):
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/documents/")
    expect(page.get_by_role("columnheader", name=re.compile("Next review"))).to_be_visible()

    show = field(page, "Show")
    pick(show, label="Review due")
    show.locator("xpath=ancestor::form").get_by_role(
        "button", name=re.compile(r"^(Show|Apply)$")
    ).click()
    expect(page).to_have_url(re.compile(r"show=due"))
    overdue = page.locator("table.vr-table tbody tr").filter(has_text="FRM-SR-004")
    expect(overdue).to_have_count(1)
    expect(overdue).to_contain_text("Overdue")
    revision = page.locator("table.vr-table tbody tr").filter(has_text="SOP-CHEM-012")
    expect(revision).to_have_count(1)
    expect(revision).to_contain_text("Revision needed")
    expect(page.locator("table.vr-table tbody tr").filter(has_text="POL-PRIV-001")).to_have_count(0)

    # A document's review period is changed, with a reason, in the form dialog.
    page.goto("/documents/")
    page.get_by_role("link", name="POL-PRIV-001", exact=True).click()
    expect(review_panel(page)).to_contain_text("Every 12 months")
    action(page, "Set review period").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    field(dialog, "Review period, in months").fill("18")
    field(dialog, "Reason").fill(
        "Synthetic: the laboratory reviews this policy every eighteen months."
    )
    dialog.get_by_role("button", name="Save review period", exact=False).click()
    expect(dialog).to_be_hidden()
    expect(review_panel(page)).to_contain_text("Every 18 months")
    expect(page.get_by_text("Review period changed").first).to_be_visible()
    expect(page.get_by_text("Every 18 months").last).to_be_visible()
    no_sideways_scroll(page, "desktop document page")
    assert page.console_errors == []


def test_an_approver_signs_a_review_on_a_phone_in_the_dark(page: Page, demo):
    from documents.services import add_months

    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    sign_in(page, "demo_technical", demo.password)
    open_document(page, "FRM-SR-004")
    expect(page.get_by_text("Review overdue").first).to_be_visible()
    review = action(page, "Review version 1")
    expect(review).to_be_visible()
    assert review.bounding_box()["height"] >= 44
    no_sideways_scroll(page, "phone document page")
    review.click()

    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_label("No change needed", exact=True).check()
    field(dialog, "Reason").fill("Complete the overdue periodic review.")
    fill_signature(dialog, "demo_technical", demo.password)
    sign = dialog.get_by_role("button", name=re.compile("^Sign"))
    sign.scroll_into_view_if_needed()
    box = sign.bounding_box()
    assert 0 <= box["x"] and box["x"] + box["width"] <= NARROW["width"] + 1
    assert box["height"] >= 44
    no_sideways_scroll(page, "phone review form")
    sign.click()

    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Review signed: no change needed.")).to_be_visible()
    panel = review_panel(page)
    expect(panel).to_contain_text("no change needed")
    # The review's day as the page shows it (the server's laboratory day at signing), so a
    # journey running across the laboratory's midnight still compares like with like.
    from datetime import date

    reviewed = date.fromisoformat(
        panel.locator("dd time").first.get_attribute("datetime")  # Last review
    )
    assert abs((reviewed - today()).days) <= 1
    expect(panel).to_contain_text(add_months(reviewed, 9).isoformat())
    expect(page.get_by_text("Review overdue")).to_have_count(0)
    expect(page.get_by_text("Version reviewed and signed").first).to_be_visible()
    no_sideways_scroll(page, "phone document page after the review")
    assert page.console_errors == []


def test_a_review_that_finds_a_revision_needed_asks_what_to_change(page: Page, demo):
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    sign_in(page, "demo_technical", demo.password)
    open_document(page, "FRM-SR-004")
    action(page, "Review version 1").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_label("Revision needed", exact=True).check()
    reason = "Record the findings of the periodic review."
    field(dialog, "Reason").fill(reason)
    fill_signature(dialog, "demo_technical", demo.password)
    dialog.get_by_role("button", name=re.compile("^Sign")).click()
    # The note's help also says "say what needs to change": match the error's own text.
    expect(dialog.get_by_text("Say what needs to change.", exact=True).first).to_be_visible()
    expect(dialog.get_by_label("Revision needed", exact=True)).to_be_checked()
    expect(field(dialog, "Reason")).to_have_value(reason)
    expect(field(dialog, "Your password")).to_have_value("")

    note = "Synthetic: the sample label section is out of date."
    field(dialog, "Note").fill(note)
    fill_signature(dialog, "demo_technical", demo.password)
    dialog.get_by_role("button", name=re.compile("^Sign")).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Review signed: revision needed.")).to_be_visible()
    notice = page.locator(".alert").filter(has_text="Revision needed:")
    expect(notice).to_contain_text(note)
    expect(review_panel(page)).to_contain_text(note)
    assert page.console_errors == []


def test_staff_without_the_approving_capability_read_the_panel_and_cannot_act(page: Page, demo):
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    sign_in(page, "demo_client_services", demo.password)
    open_document(page, "SOP-CHEM-012")
    panel = review_panel(page)
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("Every 24 months")
    expect(page.get_by_role("link", name=re.compile(r"^Review version"))).to_have_count(0)
    expect(page.get_by_role("link", name="Set review period", exact=True)).to_have_count(0)
    assert page.console_errors == []
