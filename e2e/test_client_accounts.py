"""Review an owner's active organizations and follow the counts to their lists."""

import re

import pytest
from conftest import View
from helpers import sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_owned_organization_service_and_expiring_access(page: Page, demo, view: View):
    sign_in(page, "demo_account_manager", demo.password)
    page.get_by_role("navigation", name="Dashboards").get_by_text("Client accounts").click()
    waits = page.get_by_role("table", name="Longest waits for the laboratory")
    expect(waits.locator("tbody tr")).to_have_count(5)
    service = page.get_by_role("table", name="Service by organization")
    rows = service.locator("tbody tr")
    expect(rows.first).to_be_visible()
    assert rows.count() > 1
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    links = rows.locator('td a[href*="status=active"]')
    assert sum(int(link.inner_text()) > 0 for link in links.all()) > 1
    expect(links.first).to_have_accessible_name(re.compile(r"^\d+ open tickets · Example"))
    links.first.click()
    expect(page).to_have_url(re.compile(r"/requests/\?.*account_owner=me&client=\d+&status=active"))
    expect(page.locator("main table tbody tr").first).to_be_visible()
    page.go_back()
    access = page.locator('[data-row="account-access"]')
    expect(access).to_contain_text("1 portal account")
    access.click()
    expect(page).to_have_url(
        re.compile(r"account_owner=me&active=yes&portal_before=\d{4}-\d\d-\d\d")
    )
    clients = page.locator("main table tbody tr")
    expect(clients).to_have_count(1)
    expect(clients.first).to_contain_text("Water Authority")
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    expect(page.locator("#vr-documentation")).to_contain_text("Portal access ending before")
    assert page.console_errors == []
