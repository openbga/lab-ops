"""A document's approval can be identified when the list is read without JavaScript."""

import pytest
from helpers import sign_in
from playwright.sync_api import expect

from documents.models import Version

pytestmark = pytest.mark.django_db(transaction=True)


def test_approval_has_a_visible_label_without_javascript(
    browser, browser_context_args, page, demo, view
):
    number = "POL-PRIV-001"
    approval = (
        Version.objects.filter(document__number=number, state="approved")
        .order_by("-effective_from", "-pk")
        .first()
        .approval
    )
    sign_in(page, "demo_supervisor", demo.password)
    expect(page.get_by_role("button", name="Sign in", exact=True)).to_have_count(0)
    options = {
        **browser_context_args,
        "storage_state": page.context.storage_state(),
        "viewport": view.viewport,
        "color_scheme": view.theme,
        "java_script_enabled": False,
    }
    with browser.new_context(**options) as context:
        plain = context.new_page()
        plain.goto("/documents/?q=" + number)
        table = plain.locator("table[data-vr-grid='documents.list']")
        header = table.locator("thead th[data-vr-col='approved_by']")
        row = table.locator("tbody tr").filter(
            has=plain.get_by_role("link", name=number, exact=True)
        )
        cell = row.locator("th,td").nth(header.evaluate("element => element.cellIndex"))
        expect(cell).to_be_visible()
        expect(cell).to_contain_text(approval.signer_name)
        label = "Approved by"
        generated = cell.evaluate("el => getComputedStyle(el, '::before').content")
        named = header.is_visible() or label in cell.inner_text() or label in generated
        assert named, (
            f"Visible signer has no visible '{label}' label at {view.viewport['width']} px"
        )
