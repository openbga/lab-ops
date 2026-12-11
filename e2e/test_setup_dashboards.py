import pytest
from helpers import sign_in
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_laboratory_setup_opens_its_filtered_lists(page, demo, view):
    sign_in(page, "demo_admin", demo.password)
    page.get_by_role("link", name="Laboratory setup", exact=True).click()
    main = page.get_by_role("main")
    expect(main).to_contain_text("No run recorded")
    expect(main).to_contain_text("Email notices needing attention")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("link", name="See jobs and email notices").click()
    expect(page.get_by_role("heading", name="Email notices", exact=True)).to_be_visible()
    page.go_back()
    main.locator('[data-row="teams-without-active-members"]').click()
    expect(page.get_by_role("link", name="Example intake cover", exact=True)).to_be_visible()
    page.go_back()
    main.locator('[data-row="categories-without-target"]').click()
    expect(
        page.get_by_text("No active categories without a service target", exact=True)
    ).to_be_visible()
    page.go_back()
    main.locator('[data-row="certificates-ending"]').click()
    expect(page.get_by_role("link", name="Example Federal Program")).to_be_visible()
    expect(page.get_by_role("link", name="Example Accreditation Body")).to_have_count(0)


def test_records_review_opens_its_filtered_lists(page, demo, view):
    sign_in(page, "demo_supervisor", demo.password)
    page.get_by_role("link", name="Records review", exact=True).click()
    main = page.get_by_role("main")
    expect(main).to_contain_text("Next review due")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("link", name="See audit reviews and interval").click()
    expect(page.get_by_role("heading", name="Where reviews stand")).to_be_visible()
    page.go_back()
    main.locator('[data-row="emergency-uses-waiting"]').click()
    expect(main.get_by_role("link", name="EA-", exact=False).first).to_be_visible()
    page.go_back()
    main.locator('[data-row="unused-accounts"]').click()
    expect(main.get_by_text("former_technician", exact=True)).to_be_visible()
