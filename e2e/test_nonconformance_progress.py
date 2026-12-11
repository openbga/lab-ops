import re

import pytest
from conftest import Lab, View
from helpers import sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import PHONES, check

from nonconformance.models import Nonconformance

pytestmark = pytest.mark.django_db(transaction=True)


def test_progress_and_work_summary(page: Page, demo: Lab, view: View):
    sign_in(page, "demo_supervisor", demo.password)
    record = Nonconformance.objects.get(title__startswith="Specimen storage refrigerator")
    page.goto("/quality/nonconformances/")
    row = page.get_by_role("row").filter(has_text=record.number)
    expect(row).to_contain_text("Corrective action")
    expect(row).to_contain_text("Step 3 of 5")
    markers = row.locator(".vr-nc-list-markers > span")
    expect(markers).to_have_count(5)
    expect(markers.nth(2)).to_have_class("vr-nc-list-marker-current")
    row.get_by_role("link", name=record.number).click()

    progress = page.get_by_role("region", name="Progress")
    expect(progress.get_by_role("listitem")).to_have_count(5)
    current = progress.locator('[aria-current="step"]')
    expect(current).to_contain_text("Corrective action")
    expect(current).to_contain_text("Current")
    expect(current.locator("time")).to_be_visible()
    expect(progress).to_contain_text("Move it to Verification first.")

    summary = page.get_by_role("region", name="Work summary", exact=True)
    expect(summary.get_by_role("link")).to_have_count(4)
    expect(summary.get_by_role("link", name=re.compile("^Reported results"))).to_contain_text(
        "No reported results affected"
    )
    expect(summary.get_by_role("link", name=re.compile("^Actions"))).to_contain_text(
        "1 done · 1 overdue"
    )
    for label, heading in (
        ("Reported results", "impact-heading"),
        ("Actions", "actions-heading"),
        ("CAPA", "capa-heading"),
        ("Effectiveness", "effectiveness-heading"),
    ):
        summary.get_by_role("link", name=re.compile(f"^{label}")).press("Enter")
        expect(page).to_have_url(re.compile(f"#{heading}$"))
        expect(page.locator(f"#{heading}")).to_be_in_viewport()

    page.get_by_role("button", name="Help", exact=True).first.click()
    expect(page.get_by_role("dialog", name="Page documentation")).to_contain_text("Work summary")
    page.get_by_role("button", name="Close documentation").click()
    assert page.locator("html").get_attribute("data-bs-theme") == view.theme
    if view.phone:
        problems = []
        for size in PHONES:
            page.set_viewport_size(size)
            check(page, f"Progress at {size['width']}px in {view.theme}", problems)
        assert not problems, "\n".join(problems)
