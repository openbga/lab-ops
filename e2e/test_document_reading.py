"""Read acknowledgement of controlled documents in the browser, on the demonstration laboratory:
a person asked to read a version finds it on To read and signs the acknowledgement; a supervisor
reads who has read each version and exports it; assigns a document for reading and removes the
assignment; the pages do not scroll sideways on a phone. Synthetic data only."""

import csv
import re

import pytest
from conftest import DESKTOP, NARROW, View
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature

from locations.models import INITIAL_LABORATORY_ID

pytestmark = pytest.mark.django_db(transaction=True)

NUMBER = "POL-PRIV-001"


def no_sideways_scroll(page: Page, where: str):
    page.wait_for_load_state("networkidle")
    sizes = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert sizes[0] <= sizes[1], f"{where}: page scrolls sideways ({sizes[0]} > {sizes[1]})"


SIZES = [
    pytest.param(DESKTOP, id="desktop"),
    pytest.param(NARROW, id="phone"),
]


def rows(page: Page):
    return page.locator("table.vr-table tbody tr")


def open_document(page: Page, number: str):
    page.goto("/documents/")
    page.get_by_role("link", name=number, exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(number)


def reading_panel(page: Page):
    return page.get_by_role("region", name="Reading", exact=True)


def test_a_person_asked_to_read_signs_the_acknowledgement(page: Page, demo, view: View):
    sign_in(page, "demo_client_services", demo.password)
    page.goto("/documents/")
    tabs = page.get_by_role("link", name="To read", exact=True).first
    expect(tabs).to_be_visible()
    tabs.click()
    expect(page).to_have_url(re.compile(r"/documents/to-read/$"))
    row = rows(page).filter(has_text=NUMBER)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("To read")
    expect(row).to_contain_text("2")
    row.get_by_role("link", name=NUMBER, exact=True).click()

    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("What you sign")
    if view.phone:
        no_sideways_scroll(page, "acknowledge form")
    field(dialog, "Reason").fill("I read this version for my current duties.")
    fill_signature(dialog, "demo_client_services", demo.password)
    dialog.get_by_role("button", name="Sign acknowledgement").click()

    expect(dialog).to_be_hidden()
    expect(page).to_have_url(re.compile(r"/documents/to-read/$"))
    expect(page.get_by_text(f"Acknowledged: version 2 of {NUMBER}.")).to_be_visible()
    expect(rows(page).filter(has_text=NUMBER)).to_have_count(0)
    expect(page.get_by_text("Nothing to read")).to_be_visible()

    # Show Acknowledged lists it. On a phone the filters are in the "Filter and sort" sheet.
    scope = page
    if view.phone:
        page.get_by_role("button", name=re.compile(r"^Filter and sort")).click()
        scope = page.get_by_role("dialog", name="Filter and sort")
        expect(scope).to_be_visible()
    show = field(scope, "Show")
    pick(show, label="Acknowledged")
    show.locator("xpath=ancestor::form").get_by_role(
        "button", name=re.compile(r"^(Show|Apply)$")
    ).click()
    expect(page).to_have_url(re.compile(r"show=acknowledged"))
    # Version 1, read earlier, is listed with version 2.
    acknowledged = rows(page).filter(has_text=NUMBER)
    expect(acknowledged).to_have_count(2)
    for index in range(2):
        expect(acknowledged.nth(index)).to_contain_text("Acknowledged")
        if view.phone:
            history = acknowledged.nth(index).get_by_role("link", name="Reading history")
            assert history.evaluate(
                "link => link.getBoundingClientRect().right <= "
                "link.closest('td').getBoundingClientRect().right + 1"
            )
    assert page.console_errors == []


def test_a_supervisor_reads_who_has_read_a_version_and_exports_it(page: Page, demo, tmp_path):
    sign_in(page, "demo_supervisor", demo.password)
    open_document(page, NUMBER)
    panel = reading_panel(page)
    expect(panel).to_be_visible()
    assigned = panel.get_by_role("table", name="Assigned for reading")
    expect(assigned).to_contain_text("Client services")
    expect(assigned).to_contain_text("Quality")
    versions = panel.get_by_role("table", name="Reading of each version")
    row = versions.locator("tbody tr").filter(has=page.get_by_role("link", name="Version 2"))
    expect(row).to_have_count(1)
    expect(row).to_contain_text(re.compile(r"\d"))

    row.get_by_role("link", name=re.compile(r"^Version 2")).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("Reading of version 2")
    asked = page.get_by_role("table", name=re.compile("People asked"))
    for person, status in (
        ("Demo Client Services", "Not yet acknowledged"),
        ("Demo Account Manager", "Not yet acknowledged"),
        ("Demo Supervisor", "Acknowledged"),
    ):
        match = asked.locator("tbody tr").filter(has_text=person)
        expect(match, person).to_have_count(1)
        expect(match, person).to_contain_text(status)

    laboratory = field(page, "Reader’s current laboratory")
    pick(laboratory, value=str(INITIAL_LABORATORY_ID))
    page.get_by_role("button", name="Apply", exact=True).click()
    expect(page).to_have_url(re.compile(rf"laboratory={INITIAL_LABORATORY_ID}$"))
    export = page.get_by_role("link", name="Export CSV", exact=True)
    expect(export).to_have_attribute("href", re.compile(rf"laboratory={INITIAL_LABORATORY_ID}$"))
    with page.expect_download() as download:
        export.click()
    assert download.value.suggested_filename.endswith(".csv")
    path = tmp_path / "reading.csv"
    download.value.save_as(path)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        records = list(csv.DictReader(stream))
    assert "demo_supervisor" in {record["Username"] for record in records}
    assert all(record["Reader laboratory filter"] != "All readers" for record in records)
    assert all(record["Performing laboratory"] for record in records)
    expect(asked.locator("tbody tr")).to_have_count(len(records))
    assert page.console_errors == []


@pytest.mark.parametrize("size", SIZES)
def test_a_supervisor_assigns_a_document_for_reading(page: Page, demo, size):
    page.set_viewport_size(size)
    sign_in(page, "demo_supervisor", demo.password)
    open_document(page, "FRM-SR-004")
    panel = reading_panel(page)
    assigned = panel.get_by_role("table", name="Assigned for reading")
    expect(assigned).to_contain_text("Accessioning")
    expect(assigned).not_to_contain_text("Technical")

    page.get_by_role("link", name="Assign for reading", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    # Neither a team nor a person is refused.
    dialog.get_by_role("button", name="Assign", exact=True).click()
    expect(dialog).to_be_visible()
    pick(field(dialog, "Team"), label="Technical")
    field(dialog, "Reason").fill("The Technical team now uses this form.")
    dialog.get_by_role("button", name="Assign", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(re.compile(r"^Assigned for reading\."))).to_be_visible()
    expect(assigned.locator("tbody tr").filter(has_text="Technical")).to_have_count(1)
    expect(assigned).to_contain_text("Accessioning")
    assert page.console_errors == []


@pytest.mark.parametrize("size", SIZES)
def test_a_supervisor_removes_an_assignment_with_a_reason(page: Page, demo, size):
    page.set_viewport_size(size)
    sign_in(page, "demo_supervisor", demo.password)
    open_document(page, "SOP-CHEM-012")
    assigned = reading_panel(page).get_by_role("table", name="Assigned for reading")
    technical = assigned.locator("tbody tr").filter(has_text="Technical")
    expect(technical).to_have_count(1)

    technical.get_by_role("link", name=re.compile("^Remove")).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    # A reason is required.
    dialog.get_by_role("button", name="Remove assignment").click()
    expect(dialog).to_be_visible()
    field(dialog, "Reason").fill("Synthetic: Technical no longer needs this procedure.")
    dialog.get_by_role("button", name="Remove assignment").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Assignment removed.")).to_be_visible()
    expect(assigned.locator("tbody tr").filter(has_text="Technical")).to_have_count(0)
    expect(page.get_by_text("Not assigned for reading.")).to_be_visible()
    assert page.console_errors == []


def test_the_reading_pages_do_not_scroll_sideways_on_a_phone(page: Page, demo):
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="light")
    sign_in(page, "demo_client_services", demo.password)
    page.goto("/documents/to-read/")
    expect(rows(page).filter(has_text=NUMBER)).to_have_count(1)
    no_sideways_scroll(page, "To read")
    page.get_by_role("link", name=NUMBER, exact=True).click()
    expect(page.locator("#vr-form-dialog")).to_be_visible()
    no_sideways_scroll(page, "acknowledge form")
    page.goto(page.url)  # the form's own address, drawn as the dialog opens over the list
    page.context.clear_cookies()

    sign_in(page, "demo_supervisor", demo.password)
    open_document(page, NUMBER)
    no_sideways_scroll(page, "document page with the Reading panel")
    page.get_by_role("link", name=re.compile(r"^Version 2")).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("Reading of version 2")
    no_sideways_scroll(page, "Reading of version 2")
    assert page.console_errors == []
