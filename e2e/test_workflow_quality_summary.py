"""The quality summary's CAPA counts in the browser on the demonstration laboratory, on a phone and
a desktop in both themes: a staff member without the supervisor role opens the Summary tab, goes to
CAPAs by month through On this page, reads the twelve months with their totals, and opens the CAPAs
opened for a nonconformance from their count; the page does not scroll sideways, its controls and
count links are full-size touch targets on a phone and its colours keep their contrast. Synthetic
data only."""

# Named among the workflow journeys, which sort after the other files (CI splits the journey files
# into jobs by their position in name order).

import re

import pytest
from helpers import contrast_failures, sign_in, theme_samples
from playwright.sync_api import expect
from test_phone_layout import check

from nonconformance.models import Capa

pytestmark = pytest.mark.django_db(transaction=True)

CAPA_TABLES = (
    "CAPAs by month",
    "CAPAs by what they were opened for",
    "CAPAs by area",
    "CAPA actions by month due",
    "Requests for more time by month asked",
)


def table(page, name):
    return page.get_by_role("table", name=name, exact=True)


def column(rows, index):
    return [int(row.locator("td").nth(index).inner_text().strip()) for row in rows.all()]


def test_staff_read_the_capa_counts_and_open_the_capas_behind_one(page, demo, view):
    sign_in(page, "demo_technical", demo.password)
    page.goto("/quality/nonconformances/")
    page.get_by_role("navigation", name="Quality lists").get_by_role("link", name="Summary").click()
    expect(page.get_by_role("heading", level=1, name="Quality summary")).to_be_visible()
    for name in CAPA_TABLES:
        expect(page.get_by_role("heading", level=2, name=name, exact=True)).to_be_attached()

    page.get_by_role("button", name="On this page").click()
    expect(page.get_by_role("dialog", name="On this page")).to_be_focused()
    toc = page.get_by_role("navigation", name="On this page")
    toc.get_by_role("link", name="CAPAs by month", exact=True).click()
    expect(page).to_have_url(re.compile("#capa-months-heading$"))
    expect(toc).to_be_hidden()
    heading = page.get_by_role("heading", level=2, name="CAPAs by month", exact=True)
    expect(heading).to_be_focused()
    expect(heading).to_be_in_viewport()

    months = table(page, "CAPAs by month")
    rows = months.locator("tbody tr")
    expect(rows).to_have_count(12)
    footer = months.locator("tfoot td")
    # Opened and closed add up over the months; the demonstration has opened and closed CAPAs.
    opened, closed = column(rows, 0), column(rows, 1)
    assert sum(opened) == int(footer.nth(0).inner_text()) > 0
    assert sum(closed) == int(footer.nth(1).inner_text()) > 0
    actions = table(page, "CAPA actions by month due")
    due = column(actions.locator("tbody tr"), 0)
    assert sum(due) == int(actions.locator("tfoot td").first.inner_text()) > 0

    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert not contrast_failures(theme_samples(page))
    if view.phone:
        # No sideways scrolling and every control, the count links included, at least 44px.
        problems = []
        check(page, f"quality summary {view.theme}", problems)
        assert not problems, problems
        # A stacked row labels each value with its column.
        cell = rows.first.locator("td").nth(2)
        label = cell.evaluate("el => getComputedStyle(el, '::before').content")
        assert label.strip('"') == "Median days to close"

    sources = table(page, "CAPAs by what they were opened for")
    link = sources.get_by_role(
        "link", name=re.compile(r"opened for Nonconformance: open the list$")
    )
    assert int(link.inner_text()) > 0
    link.click()
    expect(page).to_have_url(re.compile(r"/quality/capas/\?show=any&origin=nonconformance$"))
    expect(page.get_by_role("heading", level=1, name="CAPAs")).to_be_visible()
    titles = list(Capa.objects.filter(origin="nonconformance").values_list("title", flat=True))
    listed = page.locator("table.vr-table tbody tr")
    expect(listed).to_have_count(len(titles))
    for title in titles:
        expect(listed.filter(has_text=title)).to_have_count(1)
