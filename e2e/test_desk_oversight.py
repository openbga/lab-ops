"""Navigate from the supervisor's dashboard to a team and its tickets."""

import pytest
from conftest import View
from helpers import field, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_team_and_member_drill_down(page: Page, demo, view: View):
    sign_in(page, "demo_technical", demo.password)
    tabs = page.get_by_role("navigation", name="Dashboards")
    expect(tabs.get_by_role("link", name="My work")).to_have_attribute("aria-current", "page")
    tabs.get_by_role("link", name="Desk oversight").click()
    page.get_by_role("button", name="On this page").press("Enter")
    expect(page.get_by_role("dialog", name="On this page")).to_be_focused()
    index = page.get_by_role("navigation", name="On this page")
    index.get_by_role("link", name="Open tickets by team").press("Enter")
    expect(index).to_be_hidden()
    expect(page.get_by_role("heading", name="Open tickets by team")).to_be_focused()
    work = page.get_by_role("table", name="Open tickets by team")
    expect(work.locator("tbody tr")).to_have_count(1)
    expect(page.locator('[data-row="complaints-over-age"]')).to_contain_text("More than 5 days")
    expect(page.locator('[data-row="complaints-review"]')).to_have_count(0)
    work.get_by_role("link", name="Technical members").click()
    members = page.get_by_role("table", name="Members of Technical")
    expect(members).to_be_visible()
    ages = page.get_by_role("table", name="Open tickets by age")
    for cell in ages.locator("td a").all():
        assert int(cell.inner_text().split()[0]) > 0
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    overdue = members.locator("td a").last
    count = int(overdue.inner_text().split()[0])
    assert count > 0
    overdue.click()
    assert "clock=overdue" in page.url and "person=" in page.url
    expect(page.locator("main table tbody tr")).to_have_count(count)
    assert page.console_errors == []


def test_admin_sets_complaint_days(page: Page, demo, view: View):
    sign_in(page, "demo_admin", demo.password)
    page.get_by_role("link", name="Dashboard settings", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    days = field(dialog, "Complaint without a decision after (days)")
    expect(days).to_have_value("5")
    field(dialog, "Reason").fill("Review undecided complaints after two days.")
    days.fill("61")
    dialog.get_by_role("button", name="Save settings").click()
    expect(dialog).to_contain_text("Choose from 1 to 60 days.")
    days.fill("2")
    dialog.get_by_role("button", name="Save settings").click()
    expect(dialog).to_be_hidden()
    page.get_by_role("navigation", name="Dashboards").get_by_role(
        "link", name="Desk oversight"
    ).click()
    expect(page.locator('[data-row="complaints-over-age"]')).to_contain_text("More than 2 days")
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert page.console_errors == []
