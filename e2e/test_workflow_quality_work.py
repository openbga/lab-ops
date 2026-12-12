"""A supervisor and an approver follow the decisions and deadlines on Quality work."""

import pytest
from helpers import contrast_failures, sign_in, theme_samples
from playwright.sync_api import expect
from test_capa import sign_in_fresh
from test_dashboard import count_of, listed, row
from test_documentation import help_article, open_help
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def open_quality(page, view):
    page.get_by_role("navigation", name="Dashboards").get_by_role(
        "link", name="Quality work"
    ).click()
    expect(page.get_by_role("heading", name="Period counts")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert not contrast_failures(theme_samples(page))
    if view.phone:
        problems = []
        check(page, "Quality work", problems)
        assert not problems, problems


def test_quality_decisions_and_period_links(page, demo, view):
    sign_in(page, "demo_supervisor", demo.password)
    open_quality(page, view)
    expect(row(page, "Document versions for me to approve")).to_have_count(0)
    expect(row(page, "Overdue corrective actions")).to_contain_text("days past due")
    expect(page.get_by_role("link", name="Quality summary", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Audit summary", exact=True)).to_be_visible()
    overdue = row(page, "Overdue software reviews")
    assert count_of(overdue) == 1
    overdue.click()
    expect(page.get_by_role("heading", level=1, name="Review schedule")).to_be_visible()
    expect(page.locator("main table tbody")).to_contain_text("Example office supply order summary")
    assert listed(page) == 1
    page.go_back()
    verify = row(page, "CAPA actions for me to verify")
    assert count_of(verify) == 1
    verify.click()
    expect(page.get_by_role("heading", level=1, name="CAPA actions")).to_be_visible()
    assert listed(page) == 1
    expect(page.locator("main table tbody")).to_contain_text("handover checklist")
    open_help(page)
    expect(help_article(page)).to_contain_text("For me to verify")
    page.keyboard.press("Escape")
    sign_in_fresh(page, "demo_technical", demo)
    open_quality(page, view)
    expect(row(page, "CAPA plans awaiting approval")).to_have_count(0)
    approve = row(page, "Document versions for me to approve")
    assert count_of(approve) == 1
    approve.click()
    expect(page.get_by_role("heading", level=1, name="Controlled documents")).to_be_visible()
    assert listed(page) == 1
    expect(page.locator("main table tbody")).to_contain_text("SOP-CHEM-012")
    open_help(page)
    expect(help_article(page)).to_contain_text("For me to approve")
    assert page.console_errors == []
