"""The controlled documents list's master list export and the reading question, in the browser, on
the demonstration laboratory: a staff member filters the list, exports the master list as a CSV
and shows the two hidden columns; a supervisor on a phone in the dark theme uploads a version that
needs no new reading and the approver and the document page say so; the question's default and the
export for a role that cannot manage documents. Synthetic data only."""

import csv
import re

import pytest
from conftest import DESKTOP, NARROW
from helpers import column_headers, column_values, field, pick, sign_in
from playwright.sync_api import Page, expect

from documents.sample import text_pdf

pytestmark = pytest.mark.django_db(transaction=True)

HEADER = [
    "Number",
    "Title",
    "Type",
    "Owner team",
    "Status",
    "Version in effect",
    "Effective from",
    "Approved by",
    "Approved on",
    "Review period (months)",
    "Last review",
    "Last review outcome",
    "Next review",
    "Review status",
    "Retired from",
    "Approval meaning",
    "Approved at",
    "Reviewed by",
    "Review meaning",
    "Reviewed at",
    "Performing laboratory",
]
NUMBER = "POL-PRIV-001"


def no_sideways_scroll(page: Page, where: str):
    page.wait_for_load_state("networkidle")
    sizes = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert sizes[0] <= sizes[1], f"{where}: page scrolls sideways ({sizes[0]} > {sizes[1]})"


def action(scope, name: str):
    return scope.get_by_role("link", name=name, exact=True).first


def read_csv(path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == HEADER
    return [dict(zip(HEADER, row, strict=True)) for row in rows[1:]]


def test_a_staff_member_exports_the_filtered_master_list_and_shows_the_hidden_columns(
    page: Page, demo, tmp_path
):
    from documents.models import Document, DocumentType

    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/documents/")
    # Approved by and Last review are hidden until the Columns dialog shows them.
    expect(page.locator("table.vr-table tbody tr").first).to_be_visible()
    visible = [h for h in column_headers(page) if h]
    assert "Next review" in visible
    assert "Performing laboratory" in visible

    doc_type = Document.objects.get(number=NUMBER).doc_type
    type_label = dict(DocumentType.choices)[doc_type]
    expected = sorted(
        Document.objects.filter(doc_type=doc_type, retired_on__isnull=True).values_list(
            "number", flat=True
        )
    )
    other_types = Document.objects.exclude(doc_type=doc_type).count()
    assert other_types, "the demonstration laboratory should hold documents of other types"

    type_field = field(page, "Type")
    pick(type_field, label=type_label)
    type_field.locator("xpath=ancestor::form").get_by_role(
        "button", name=re.compile(r"^(Show|Apply)$")
    ).click()
    expect(page).to_have_url(re.compile(r"doc_type="))
    page.wait_for_load_state("networkidle")
    listed = [n.strip() for n in column_values(page, "Number")]
    assert NUMBER in listed
    assert sorted(listed) == expected

    export = page.get_by_role("link", name="Export master list", exact=True)
    expect(export).to_be_visible()
    assert "doc_type=" in export.get_attribute("href")
    with page.expect_download() as download:
        export.click()
    file = download.value
    assert re.fullmatch(r"documents-master-list-\d{8}-\d{6}\.csv", file.suggested_filename)
    path = tmp_path / "master-list.csv"
    file.save_as(path)
    rows = read_csv(path)
    numbers = [row["Number"] for row in rows]
    assert numbers == sorted(listed), "the export lists what the list lists, by number"
    assert {row["Type"] for row in rows} == {type_label}
    mine = next(row for row in rows if row["Number"] == NUMBER)
    assert mine["Performing laboratory"] == Document.objects.get(number=NUMBER).laboratory_label
    from documents.models import Version

    version = (
        Version.objects.filter(document__number=NUMBER, state="approved")
        .order_by("-effective_from", "-pk")
        .first()
    )
    assert mine["Version in effect"] == str(version.label)
    assert mine["Approved by"] == version.approval.signer_name
    assert mine["Approved by"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", mine["Approved on"])
    assert mine["Status"] == "Effective"

    # Show Approved by and Last review in the Columns dialog.
    page.get_by_role("button", name="Columns", exact=True).click()
    dialog = page.get_by_role("dialog", name="Columns", exact=True)
    expect(dialog).to_be_visible()
    for name in ("Approved by", "Last review"):
        dialog.get_by_label(name, exact=True).check()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    headers = column_headers(page)
    assert "Approved by" in headers and "Last review" in headers
    approvers = dict(
        zip(column_values(page, "Number"), column_values(page, "Approved by"), strict=True)
    )
    assert mine["Approved by"] in approvers[NUMBER]
    last = column_values(page, "Last review")
    assert len(last) == len(listed)
    no_sideways_scroll(page, "desktop list with the shown columns")
    assert page.console_errors == []


def test_a_supervisor_uploads_a_version_needing_no_new_reading_on_a_phone_in_the_dark(
    page: Page, demo
):
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/documents/")
    page.get_by_role("link", name=NUMBER, exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(NUMBER)
    no_sideways_scroll(page, "phone document page")
    upload = action(page, "Upload a version")
    expect(upload).to_be_visible()
    upload.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()

    yes = dialog.get_by_label("Yes, people need to read it", exact=True)
    no = dialog.get_by_label("No new reading needed", exact=True)
    expect(yes).to_be_checked()
    expect(no).not_to_be_checked()
    no.scroll_into_view_if_needed()
    box = dialog.locator("label[for=id_needs_reading_1]").bounding_box()
    assert box["height"] >= 44, "the choice's label is a 44 px target (docs/ui-standards.md)"
    no.check()
    expect(no).to_be_checked()
    dialog.locator("input[type=file]").set_input_files(
        {
            "name": "privacy-policy.pdf",
            "mimeType": "application/pdf",
            "buffer": text_pdf(["Synthetic privacy policy", "Corrected spelling"]),
        }
    )
    field(dialog, "Version").fill("9")
    field(dialog, "Change summary").fill("Synthetic: corrected spelling, no change to the work.")
    no_sideways_scroll(page, "phone upload form")
    submit = dialog.get_by_role("button", name="Upload version", exact=False)
    submit.scroll_into_view_if_needed()
    assert submit.bounding_box()["height"] >= 44
    submit.click()
    expect(dialog).to_be_hidden()
    way = page.get_by_role("region", name=re.compile("^Version on its way"))
    expect(way).to_contain_text("Draft")
    expect(way).to_contain_text("No new reading needed")
    no_sideways_scroll(page, "phone document page with a draft")

    action(page, "Send for approval").click()
    expect(dialog).to_be_visible()
    field(dialog, "Reason").fill("Send the spelling correction for review.")
    dialog.get_by_role("button", name="Send for approval", exact=True).click()
    expect(page.get_by_text("Version sent for approval.")).to_be_visible()
    document_url = page.url
    page.wait_for_load_state("networkidle")
    page.context.clear_cookies()

    sign_in(page, "demo_technical", demo.password)
    page.goto(document_url)
    action(page, "Approve version").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    reading = dialog.locator("dt", has_text="Reading")
    expect(reading).to_be_visible()
    expect(reading.locator("xpath=following-sibling::dd[1]")).to_have_text(
        re.compile(r"No new reading needed")
    )
    no_sideways_scroll(page, "phone approve version")
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    dialog.press("Escape")
    expect(dialog).to_be_hidden()

    # The history line says it.
    expect(page.get_by_text("no new reading needed", exact=False).first).to_be_visible()
    assert "no new reading needed" in page.locator("main").inner_text()
    no_sideways_scroll(page, "phone document page, history")
    assert page.console_errors == []


def test_yes_is_chosen_by_default_and_every_staff_role_can_export(page: Page, demo):
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/documents/")
    page.get_by_role("link", name=NUMBER, exact=True).click()
    action(page, "Upload a version").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_label("Yes, people need to read it", exact=True)).to_be_checked()
    expect(dialog.get_by_label("No new reading needed", exact=True)).not_to_be_checked()
    expect(dialog).to_contain_text("Do people need to read this version?")
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    dialog.press("Escape")
    expect(dialog).to_be_hidden()

    page.context.clear_cookies()
    sign_in(page, "demo_client_services", demo.password)
    page.goto("/documents/")
    expect(page.get_by_role("link", name="New document", exact=True)).to_have_count(0)
    export = page.get_by_role("link", name="Export master list", exact=True)
    expect(export).to_be_visible()
    with page.expect_download() as download:
        export.click()
    assert download.value.suggested_filename.endswith(".csv")
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
