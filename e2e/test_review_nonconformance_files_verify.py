"""Long evidence descriptions and withdrawal reasons in the supported layouts."""

import pytest
from helpers import field, sign_in
from playwright.sync_api import expect
from test_nonconformance_files import file_row, owned_record

from attachments.inspection import inspect_bytes
from nonconformance import services

pytestmark = pytest.mark.django_db(transaction=True)


def fits(container):
    measured = container.evaluate("el => [el.scrollWidth, el.clientWidth]")
    assert measured[0] <= measured[1] + 1, measured


def test_long_withdrawal_details_fit_the_form_record_and_history(page, demo, view):
    record = owned_record()
    description = "ThermometerReference" * 10
    reason = "InstrumentCorrection" * 100
    [stored] = services.add_files(
        reason="Support the investigation with evidence.",
        actor=record.owner,
        nc=record,
        expected_revision=record.revision,
        files=[inspect_bytes("verify-shift.txt", b"Evening check 4 C")],
        description=description,
    )
    sign_in(page, "demo_supervisor", demo.password)
    path = f"/quality/nonconformances/{record.pk}/"
    page.goto(f"{path}files/{stored.pk}/withdraw/")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    label = page.get_by_text(description, exact=True)
    expect(label).to_be_visible()
    fits(label.locator(".."))
    fits(page.locator("html"))
    page.get_by_role("link", name="Cancel", exact=True).click()
    row = file_row(page, stored.original_name)
    row.get_by_role("link", name=f"Withdraw {stored.original_name}").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text(description, exact=True)).to_be_visible()
    fits(dialog.get_by_text(description, exact=True).locator(".."))
    field(dialog, "Reason").fill(reason)
    dialog.get_by_role("button", name="Withdraw file", exact=True).click()
    expect(row).to_contain_text(reason)
    fits(row.locator("xpath=ancestor::table/parent::*"))
    entry = page.locator(".vr-history-item").filter(has_text=reason)
    expect(entry).to_contain_text("File withdrawn")
    fits(entry)
    fits(page.locator("html"))
