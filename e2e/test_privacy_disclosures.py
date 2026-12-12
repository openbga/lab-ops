"""From a scoped ticket through correction to a private, one-person accounting."""

import csv
import os
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import contrast_failures, field, pick, sign_in, theme_samples
from playwright.sync_api import Page, expect

from privacy.models import Disclosure

pytestmark = pytest.mark.django_db(transaction=True)


def _check(page, view, name):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator(".vr-table-wrap").evaluate_all(
        "tables => tables.every(table => table.scrollWidth <= table.clientWidth + 1)"
    )
    assert not contrast_failures(theme_samples(page))
    if folder := os.environ.get("DISCLOSURE_SCREENSHOTS"):
        size = "phone" if view.phone else "desktop"
        page.screenshot(path=Path(folder) / f"{name}-{view.theme}-{size}.png")


def test_disclosure_journey(page: Page, demo, view):
    widths = (360, 430) if view.phone else (1280, 1366)
    page.set_viewport_size({**view.viewport, "width": widths[view.theme == "dark"]})
    row = Disclosure.objects.get()
    when = row.disclosed_on.isoformat()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("privacy:disclosures"))
    ticket = page.get_by_role("link", name=row.ticket.number, exact=True)
    expect(ticket).to_be_visible()
    _check(page, view, "list")
    ticket.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_contain_text(row.ticket.number)
    _check(page, view, "ticket")
    page.get_by_role("link", name="Record disclosure").press("Enter")
    dialog = page.get_by_role("dialog", name="Record disclosure")
    expect(dialog).to_be_visible()
    _check(page, view, "record")
    dialog.locator("[data-vr-documentation-toggle]").click()
    expect(page.locator("#vr-documentation")).to_contain_text("Record a disclosure for a person")
    page.get_by_role("button", name="Close documentation").click()
    pick(field(dialog, "Record on"), label="Ticket only")
    field(dialog, "Date disclosed").fill(when)
    field(dialog, "Recipient").fill("Example archives")
    field(dialog, "Information disclosed").fill("Report date")
    dialog.get_by_role("button", name="Record disclosure").press("Enter")
    expect(field(dialog, "Purpose")).to_be_focused()
    expect(field(dialog, "Recipient")).to_have_value("Example archives")
    field(dialog, "Purpose").fill("Review")
    dialog.get_by_role("button", name="Record disclosure").click()
    table = page.get_by_role("table", name="Disclosures", exact=True)
    expect(table).to_contain_text("Example archives")
    table.get_by_role("row").filter(has_text=row.recipient).get_by_role("link").press("Enter")
    dialog = page.get_by_role("dialog", name="Correct disclosure")
    expect(field(dialog, "Recipient")).to_have_value(row.recipient)
    _check(page, view, "correct")
    field(dialog, "Recipient").fill("Corrected example office")
    field(dialog, "Reason for correction").fill("Example review of recipient")
    dialog.get_by_role("button", name="Correct disclosure").press("Enter")
    expect(table).to_contain_text("Corrected example office")
    page.get_by_role("link", name="Accounting of disclosures").press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Accounting of disclosures")
    assert row.person.link.identifier not in page.content()
    field(page, "From").fill(when)
    field(page, "Through").fill(when)
    field(page, "Through").press("Tab")
    _check(page, view, "accounting")
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    expect(page.locator("#vr-documentation")).to_contain_text("Download a period")
    page.get_by_role("button", name="Close documentation").click()
    with page.expect_download() as download:
        page.get_by_role("button", name="Export CSV").press("Enter")
    with download.value.path().open(encoding="utf-8-sig") as source:
        [exported] = list(csv.DictReader(source))
    assert exported["Recipient"] == "Corrected example office"
    assert not page.console_errors
