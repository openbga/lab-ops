"""The server's approval label stays with its value under saved and unscripted layouts."""

import pytest
from helpers import sign_in
from playwright.sync_api import expect

from accounts.models import User
from core.models import UserPreference
from documents.models import Review

pytestmark = pytest.mark.django_db(transaction=True)


def column_cell(table, number, key):
    header = table.locator(f'thead th[data-vr-col="{key}"]')
    index = header.evaluate("el => el.cellIndex")
    row = table.locator("tbody tr").filter(has_text=number)
    return row.locator("th, td").nth(index)


def test_the_approval_label_follows_its_column_and_both_facts_show_without_script(
    page, browser, browser_context_args, demo, view
):
    user = User.objects.get(username="demo_supervisor")
    UserPreference.objects.create(
        user=user,
        key="grid:documents.list:v2",
        value={"order": ["number", "approved_by", "last_review"], "hidden": ["last_review"]},
    )
    number = "SOP-CHEM-012"
    empty = "EXT-ANA-002"
    review = Review.objects.get(document__number=number)
    signer = review.version.approval.signer_name
    sign_in(page, user.username, demo.password)
    page.goto("/documents/")
    table = page.locator('table[data-vr-grid="documents.list"]')
    expect(table).to_have_attribute("data-vr-grid-ready", "true")
    expect(table.locator("thead th").nth(1)).to_have_attribute("data-vr-col", "approved_by")
    expect(table.locator('thead th[data-vr-col="last_review"]')).to_have_count(0)

    def check_approvals(grid):
        approved = column_cell(grid, number, "approved_by")
        expect(approved).to_be_visible()
        expect(approved).to_contain_text(signer)
        blank = column_cell(grid, empty, "approved_by")
        expect(blank).to_be_visible()
        expect(blank).to_have_text("—")
        for cell in (approved, blank):
            if view.phone:
                assert "Approved by" in cell.evaluate(
                    "el => getComputedStyle(el, '::before').content"
                )
            else:
                expect(grid.locator('thead th[data-vr-col="approved_by"]')).to_be_visible()

    check_approvals(table)
    options = {
        **browser_context_args,
        "viewport": view.viewport,
        "color_scheme": view.theme,
        "storage_state": page.context.storage_state(),
        "java_script_enabled": False,
    }
    with browser.new_context(**options) as context:
        plain = context.new_page()
        plain.goto("/documents/")
        table = plain.locator('table[data-vr-grid="documents.list"]')
        check_approvals(table)
        latest = column_cell(table, number, "last_review")
        expect(latest).to_be_visible()
        expect(latest).to_contain_text(review.reviewed_on.isoformat())
        expect(latest).to_contain_text("Revision needed")
        expect(column_cell(table, empty, "last_review")).to_have_text("—")
