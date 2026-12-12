"""The four supported width and theme combinations, with an existing user's saved layout."""

import csv
from pathlib import Path

import pytest
from helpers import column_headers, sign_in
from playwright.sync_api import expect

from accounts.models import User
from core.models import UserPreference
from documents.models import Document

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page):
    widths = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert widths[0] <= widths[1], widths


def test_saved_layout_and_reading_pages(page, demo, view):
    supervisor = User.objects.get(username="demo_supervisor")
    UserPreference.objects.create(
        user=supervisor,
        key="grid:documents.list:v1",
        value={"order": ["number", "title"], "hidden": ["title"]},
    )
    sign_in(page, supervisor.username, demo.password)
    page.goto("/documents/?q=POL-PRIV")
    export = page.get_by_role("link", name="Export master list")
    expect(export).to_be_visible()
    page.wait_for_load_state("networkidle")
    headers = column_headers(page)
    assert "Title" in headers
    assert "Approved by" not in headers and "Last review" not in headers
    fits(page)
    with page.expect_download() as started:
        export.click()
    with Path(started.value.path()).open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert [row["Number"] for row in rows] == ["POL-PRIV-001"]
    assert rows[0]["Approved by"].strip()
    page.get_by_role("link", name="POL-PRIV-001", exact=True).click()
    current = page.get_by_role("region", name="Version in effect", exact=True)
    expect(current).to_contain_text("People need to read it")
    fits(page)
    page.get_by_role("link", name="Upload a version", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.get_by_label("Yes, people need to read it", exact=True)).to_be_checked()
    no = dialog.get_by_label("No new reading needed", exact=True)
    no.check()
    expect(no).to_be_checked()
    fits(page)
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Discard changes", exact=True).click()
    expect(dialog).to_be_hidden()
    page.context.clear_cookies()
    sign_in(page, "demo_technical", demo.password)
    pending = Document.objects.get(number="SOP-CHEM-012")
    page.goto(f"/documents/{pending.pk}/")
    page.get_by_role("link", name="Approve version", exact=True).click()
    reading = dialog.locator("dt", has_text="Reading")
    expect(reading).to_be_visible()
    expect(reading.locator("xpath=following-sibling::dd[1]")).to_have_text("People need to read it")
    fits(page)
    assert page.console_errors == []


def test_default_columns_with_scripts_disabled(browser, browser_context_args, page, demo):
    sign_in(page, "demo_supervisor", demo.password)
    expect(page.get_by_role("button", name="Sign in", exact=True)).to_have_count(0)
    with browser.new_context(
        **browser_context_args,
        storage_state=page.context.storage_state(),
        java_script_enabled=False,
    ) as context:
        plain = context.new_page()
        plain.goto("/documents/")
        expect(plain.get_by_role("link", name="Export master list")).to_be_visible()
        visible_headers = plain.get_by_role("columnheader").all_text_contents()
        visible_labels = [label.strip() for label in visible_headers]
        assert "Title" in visible_labels
        # Adapted (round 1 resolution): column visibility is the script's (static/js/grid.js); the
        # page help says a browser without script shows every column, and so it does.
        extra = sorted({"Approved by", "Last review"}.intersection(visible_labels))
        assert extra == ["Approved by", "Last review"]
    page.goto("/documents/")
    page.wait_for_load_state("networkidle")
    expect(page.get_by_role("columnheader", name="Approved by")).to_have_count(0)


def test_rejected_upload_keeps_no_when_the_file_is_chosen_again(page, demo):
    from helpers import field

    from documents.models import Version
    from documents.sample import text_pdf

    sign_in(page, "demo_supervisor", demo.password)
    document = Document.objects.get(number="POL-PRIV-001")
    page.goto(f"/documents/{document.pk}/")
    page.get_by_role("link", name="Upload a version", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    no = dialog.get_by_label("No new reading needed", exact=True)
    no.check()
    upload = dialog.locator("input[type=file]")
    pdf = {"name": "sample.pdf", "mimeType": "application/pdf", "buffer": text_pdf(["Example"])}
    upload.set_input_files(pdf)
    label = field(dialog, "Version")
    label.fill("2")
    field(dialog, "Change summary").fill("Spelling correction.")
    save = dialog.get_by_role("button", name="Upload version", exact=True)
    save.click()
    expect(
        dialog.get_by_text("Another version of this document has this label.", exact=True).first
    ).to_be_visible()
    expect(no).to_be_checked()
    label.fill("3")
    upload.set_input_files(pdf)
    save.click()
    expect(dialog).to_be_hidden()
    assert Version.objects.get(document=document, label="3").needs_reading is False
    assert page.console_errors == []
