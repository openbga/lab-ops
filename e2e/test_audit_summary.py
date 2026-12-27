"""The audit summary of the internal audits module (/audits/summary/) in the browser, on the
demonstration laboratory: a staff member reaches it from the audit list and reads its sections and
counts (desktop, light); it fits a phone in the dark theme with stacked rows and 44 px controls; a
response past its date shows in its band and leads to the findings list; and the finding classes
button sits on the findings list, no longer on the audit list."""

import re
from datetime import timedelta

import pytest
from conftest import DESKTOP, NARROW, Lab
from helpers import sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

SECTIONS = [
    "Audits by month",
    "Findings by class",
    "Findings by area",
    "Responses past their date",
]

# Controls a finger must hit (as e2e/test_phone_layout.py): a link in running text is exempt.
SMALL_CONTROLS = """() => {
  const found = [];
  const inText = el => el.tagName === 'A' && getComputedStyle(el).display === 'inline'
    && !!el.closest('p, td, dd, .form-text, label, .alert, .breadcrumb');
  const controls = 'a[href], button, input:not([type=hidden]), select, summary';
  for (const el of document.querySelectorAll(controls)) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || getComputedStyle(el).visibility === 'hidden') continue;
    if (el.closest('[hidden], .visually-hidden, .visually-hidden-focusable, .d-none')) continue;
    if (inText(el)) continue;
    if (r.height < 43.5) {
      const name = (el.innerText || '').trim().slice(0, 40);
      found.push(`${el.tagName.toLowerCase()} "${name}" ${Math.round(r.height)}px`);
    }
  }
  return found;
}"""


def no_sideways_scroll(page: Page, where: str):
    page.wait_for_load_state("networkidle")
    sizes = page.evaluate("() => [document.scrollingElement.scrollWidth, window.innerWidth]")
    assert sizes[0] <= sizes[1], f"{where}: page scrolls sideways ({sizes[0]} > {sizes[1]})"


def card(page: Page, title: str):
    """The table card whose h2 is `title`."""
    return page.locator("section.card").filter(
        has=page.get_by_role("heading", level=2, name=re.compile(rf"^{re.escape(title)}"))
    )


def numbers(row) -> list[int]:
    return [int(text) for text in row.locator("td").all_inner_texts()]


def programme_card(page: Page):
    # The programme's number comes from a sequence the database keeps between journeys.
    return page.locator("section.card").filter(
        has=page.get_by_role("heading", level=2, name=re.compile(r"^Audits against PRG-\d{6}$"))
    )


def test_staff_open_the_audit_summary_from_the_audit_list(page: Page, demo: Lab):
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    sign_in(page, "demo_technical", demo.password)

    page.goto("/audits/")
    page.get_by_role("link", name="Audit summary", exact=True).click()
    expect(page).to_have_url(re.compile(r"/audits/summary/$"))
    expect(page.get_by_role("heading", level=1)).to_have_text("Audit summary")
    expect(page.get_by_role("link", name="Audit programmes", exact=True).first).to_be_visible()
    expect(page.get_by_role("link", name="Audit findings", exact=True).first).to_be_visible()

    # The table of contents reaches every section.
    page.get_by_role("button", name="On this page").click()
    expect(page.get_by_role("dialog", name="On this page")).to_be_focused()
    toc = page.get_by_role("navigation", name=re.compile("On this page", re.I))
    expect(toc.get_by_role("link", name=re.compile(r"^Audits against PRG-\d{6}$"))).to_be_visible()
    for name in SECTIONS:
        expect(toc.get_by_role("link", name=name, exact=True)).to_be_visible()
    toc.get_by_role("link", name="Findings by area", exact=True).click()
    expect(page).to_have_url(re.compile(r"#areas-heading$"))
    expect(toc).to_be_hidden()
    expect(page.locator("#areas-heading")).to_be_focused()

    # The programme: item rows and a Programme row that is their sum, state by state.
    programme = programme_card(page)
    expect(programme.get_by_role("columnheader", name="Audits in the period")).to_be_visible()
    for state in ("Audited", "In progress", "Overdue", "Planned", "Due", "Not yet due"):
        expect(programme.get_by_role("columnheader", name=state, exact=True)).to_be_visible()
    rows = programme.locator("tbody tr")
    assert rows.count() >= 2
    item_rows = [numbers(rows.nth(i)) for i in range(rows.count())]
    totals = numbers(programme.locator("tfoot tr"))
    assert totals == [sum(column) for column in zip(*item_rows, strict=True)]
    assert totals[0] == sum(totals[1:]) == 9  # 9 parts; the seed places them relative to now
    expect(programme.locator("time").first).to_be_visible()

    # Audits by month: twelve months and a total row; the demonstration signed 2 reports.
    months = card(page, "Audits by month")
    expect(months.locator("tbody tr")).to_have_count(12)
    month_totals = numbers(months.locator("tfoot tr"))
    assert month_totals[1] == 2  # reports signed
    assert month_totals[2] + month_totals[3] == month_totals[1]
    assert month_totals[2] == 2  # both planned from the programme

    # Findings by class: 4 findings, closed and open add up, rows add up to the total.
    classes = card(page, "Findings by class")
    class_rows = classes.locator("tbody tr")
    class_totals = numbers(classes.locator("tfoot tr"))
    assert class_totals[0] == 4
    assert class_totals[1] + class_totals[2] == 4
    by_class = [numbers(class_rows.nth(i)) for i in range(class_rows.count())]
    assert [sum(c) for c in zip(*by_class, strict=True)] == class_totals
    expect(classes.get_by_role("rowheader", name="Minor nonconformity")).to_be_visible()
    expect(classes.get_by_role("rowheader", name="Opportunity for improvement")).to_be_visible()

    # Findings by area.
    areas = card(page, "Findings by area")
    expect(areas.get_by_role("rowheader", name="Client services")).to_be_visible()
    expect(areas.get_by_role("rowheader", name="Specimen reception")).to_be_visible()

    # One response is past its date in the demonstration, by about ten days: the finding of the
    # complaint handling audit, which the account manager's My work counts too.
    past = card(page, "Responses past their date")
    row = past.locator("tbody tr").filter(
        has=page.get_by_role("rowheader", name="Minor nonconformity")
    )
    expect(row).to_have_count(1)
    assert numbers(row) == [1, 0, 0, 1]  # in "1 to 30 days"
    assert numbers(past.locator("tfoot tr")) == [1, 0, 0, 1]
    expect(past.get_by_role("link", name="Overdue findings")).to_have_count(1)

    no_sideways_scroll(page, "summary desktop")
    assert page.console_errors == []


def test_the_audit_summary_fits_a_phone_in_the_dark_theme(page: Page, demo: Lab):
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    sign_in(page, "demo_technical", demo.password)
    page.goto("/audits/summary/")
    expect(page.get_by_role("heading", level=1)).to_have_text("Audit summary")
    no_sideways_scroll(page, "summary phone")

    # Stacked rows: every value cell carries its column header as its label.
    programme = programme_card(page)
    cell = programme.locator("tbody tr").first.locator("td").first
    expect(cell).to_have_attribute("data-vr-label", "Audits in the period")
    labels = (
        programme.locator("tbody tr")
        .first.locator("td")
        .evaluate_all("cells => cells.map(c => c.dataset.vrLabel)")
    )
    assert labels == [
        "Audits in the period",
        "Audited",
        "In progress",
        "Overdue",
        "Planned",
        "Due",
        "Not yet due",
    ]
    assert cell.evaluate("el => getComputedStyle(el, '::before').content") != "none"
    for title in SECTIONS[:3]:
        table = card(page, title).locator("table")
        for row in table.locator("tbody tr, tfoot tr").all()[:2]:
            for value in row.locator("td").all():
                assert value.get_attribute("data-vr-label"), title
        assert table.evaluate("el => getComputedStyle(el.querySelector('tr')).display") != ""
    # The sticky header row is not shown as a table row: cards, not a wide grid.
    assert programme.locator("table").evaluate("el => el.scrollWidth <= el.clientWidth + 1")

    assert page.evaluate(SMALL_CONTROLS) == []
    assert page.console_errors == []


def test_a_response_past_its_date_is_counted_and_leads_to_the_findings(page: Page, demo: Lab):
    from internal_audits import services
    from internal_audits.models import Finding

    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    # The demonstration has one response past its date, in "1 to 30 days". The service refuses a
    # response date before today, so another seeded open finding is moved back, further: the
    # same state an open finding reaches when its date passes.
    today = services.laboratory_today()
    open_findings = Finding.objects.filter(closed_at__isnull=True, withdrawn_at__isnull=True)
    seeded = open_findings.get(respond_by__lt=today)
    finding = open_findings.exclude(pk=seeded.pk).exclude(respond_by=None).first()
    Finding.objects.filter(pk=finding.pk).update(respond_by=today - timedelta(days=40))
    same_class = finding.finding_class.strip() == seeded.finding_class.strip()

    sign_in(page, "demo_technical", demo.password)
    page.goto("/audits/summary/")
    past = card(page, "Responses past their date")
    row = past.locator("tbody tr").filter(
        has=page.get_by_role("rowheader", name=finding.finding_class.strip())
    )
    expect(row).to_have_count(1)
    # The moved finding is in "31 to 90 days", beside the seeded one where their class is one.
    assert numbers(row) == ([1, 1, 0, 2] if same_class else [0, 1, 0, 1])
    assert numbers(past.locator("tfoot tr")) == [1, 1, 0, 2]
    page.wait_for_load_state("networkidle")

    past.get_by_role("link", name="Overdue findings").click()
    expect(page).to_have_url(re.compile(r"/audits/findings/\?show=overdue$"))
    expect(page.get_by_role("heading", level=1)).to_have_text("Audit findings")
    rows = page.locator("table.vr-table tbody tr")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("Response overdue")
    page.wait_for_load_state("networkidle")


def test_finding_classes_moved_to_the_findings_list(page: Page, demo: Lab):
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    sign_in(page, "demo_supervisor", demo.password)

    page.goto("/audits/")
    expect(page.get_by_role("link", name="Audit summary", exact=True).first).to_be_visible()
    expect(page.get_by_role("link", name="Finding classes")).to_have_count(0)

    page.get_by_role("link", name="Audit findings", exact=True).first.click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Audit findings")
    page.get_by_role("link", name="Finding classes", exact=True).click()
    expect(page).to_have_url(re.compile(r"/audits/classes/$"))
    expect(page.get_by_role("heading", level=1)).to_have_text("Finding classes")
    page.wait_for_load_state("networkidle")
