"""Controlled documents in the browser, on the demonstration laboratory (module on, five synthetic
documents): a supervisor adds a document, uploads a version and sends it for approval, an approver
signs it with a password (a wrong one signs nothing), the supervisor sets the effective date and
client services read and download the version in effect; the list and a document page on a phone in
both themes; and the module switched off. Synthetic data only."""

import re

import pytest
from conftest import NARROW
from helpers import expect_no_staff_link, field, pick, sign_in
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature

from documents.sample import text_pdf

pytestmark = pytest.mark.django_db(transaction=True)

NUMBER = "SOP-E2E-001"
TITLE = "Synthetic freezer log procedure"
SUMMARY = "Synthetic first issue."


def switch(page: Page, demo, username: str):
    page.context.clear_cookies()
    sign_in(page, username, demo.password)


def action(scope, name: str):
    return scope.get_by_role("link", name=name, exact=True).first


def open_document(page: Page, number: str):
    page.goto("/documents/")
    page.get_by_role("link", name=number, exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(number)


def no_sideways_scroll(page: Page):
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    ), "the page scrolls sideways"


def test_a_document_goes_from_draft_to_in_effect_and_is_read_by_everyone(page: Page, demo):
    from locations.models import PerformingLaboratory

    laboratory = PerformingLaboratory.objects.create(name="Example west annex", code="WESTDOC")
    # The supervisor adds the document and uploads its first version.
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/documents/")
    action(page, "New document").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    field(dialog, "Number").fill(NUMBER)
    field(dialog, "Title").fill(TITLE)
    pick(field(dialog, "Type"), label="Procedure")
    pick(field(dialog, "Owner team"), index=1)
    pick(field(dialog, "Performing laboratory"), label=laboratory.name)
    dialog.get_by_role("button", name="Create document", exact=True).click()
    expect(page.get_by_text("Document added.", exact=False)).to_be_visible()
    expect(page.get_by_role("heading", level=1)).to_contain_text(NUMBER)
    expect(page.get_by_role("region", name="Details")).to_contain_text(laboratory.name)
    expect(page.get_by_text("No version in effect").first).to_be_visible()

    action(page, "Upload a version").click()
    expect(dialog).to_be_visible()
    dialog.locator("input[type=file]").set_input_files(
        {
            "name": "freezer-log.pdf",
            "mimeType": "application/pdf",
            "buffer": text_pdf(["Synthetic freezer log procedure", "Version 1"]),
        }
    )
    field(dialog, "Version").fill("1")
    field(dialog, "Change summary").fill(SUMMARY)
    dialog.get_by_role("button", name="Upload version", exact=False).click()
    expect(dialog).to_be_hidden()
    version_panel = page.get_by_role("region", name=re.compile("^Version on its way"))
    expect(version_panel).to_contain_text("Draft")
    expect(version_panel).to_contain_text(SUMMARY)

    action(page, "Send for approval").click()
    expect(dialog).to_be_visible()
    field(dialog, "Reason").fill("The draft is ready for review.")
    dialog.get_by_role("button", name="Send for approval", exact=True).click()
    expect(page.get_by_text("Version sent for approval.")).to_be_visible()
    expect(version_panel).to_contain_text("In review")
    document_url = page.url

    # The approver reads what it signs; a wrong password signs nothing; the right one signs.
    switch(page, demo, "demo_technical")
    page.goto(document_url)
    action(page, "Approve version").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("What you sign")
    expect(dialog).to_contain_text(laboratory.name)
    expect(dialog).to_contain_text(NUMBER)
    sign = dialog.get_by_role("button", name="Sign approval", exact=True)
    expect(dialog).to_contain_text("Changes since the last signature")
    field(dialog, "Reason").fill("Checked the draft and its file.")
    fill_signature(dialog, "demo_technical", "not-the-password-" + demo.password[:4])
    sign.click()
    expect(dialog).to_contain_text("Incorrect password.")
    from documents.models import Version

    assert Version.objects.get(document__number=NUMBER).state == "in_review"
    fill_signature(dialog, "demo_technical", demo.password)
    sign.click()
    expect(page.get_by_text("Version approved.", exact=False)).to_be_visible()
    expect(dialog).to_be_hidden()
    assert Version.objects.get(document__number=NUMBER).state == "approved"

    # The supervisor sets the effective date (today, the form's own default).
    switch(page, demo, "demo_supervisor")
    page.goto(document_url)
    action(page, "Set effective date").click()
    expect(dialog).to_be_visible()
    field(dialog, "Reason").fill("The laboratory begins using the procedure today.")
    dialog.get_by_role("button", name="Set effective date", exact=True).click()
    expect(page.get_by_text("Effective date set.")).to_be_visible()
    expect(page.get_by_role("region", name=re.compile("^Version in effect"))).to_contain_text(
        "Approved"
    )

    action(page, "Record history").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("Record history")
    expect(page.get_by_role("main")).to_contain_text("Checked the draft and its file.")

    # Client services read the version in effect and download it; they see no other versions.
    switch(page, demo, "demo_client_services")
    page.goto("/documents/")
    row = page.locator("table.vr-table tbody tr").filter(has_text=NUMBER)
    expect(row).to_contain_text("Effective")
    expect(row).to_contain_text(TITLE)
    expect(row).to_contain_text(laboratory.name)
    page.get_by_role("link", name=NUMBER, exact=True).click()
    current = page.get_by_role("region", name=re.compile("^Version in effect"))
    expect(current).to_contain_text("Version")
    expect(current).to_contain_text("1")
    expect(page.get_by_text("Effective").first).to_be_visible()
    expect(page.get_by_role("link", name="Record history", exact=True)).to_have_count(0)
    expect(page.get_by_role("heading", name=re.compile("^All versions"))).to_have_count(0)
    expect(page.get_by_role("heading", name=re.compile("^Version on its way"))).to_have_count(0)
    with page.expect_download() as download:
        current.get_by_role("link", name=re.compile("^Download version")).click()
    assert download.value.suggested_filename.endswith(".pdf")
    assert page.console_errors == []


def test_a_form_open_before_a_change_is_refused_as_stale(page: Page, demo):
    sign_in(page, "demo_supervisor", demo.password)
    open_document(page, "EXT-ANA-002")
    action(page, "Send for approval").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    from documents.models import Document

    document = Document.objects.get(number="EXT-ANA-002")
    # The dialog shell appears while the form is still loading. Change the record only
    # after the browser has received the earlier revision that this test will submit.
    expect(dialog.locator('[name="expected_revision"]')).to_have_value(str(document.revision))
    Document.objects.filter(pk=document.pk).update(revision=document.revision + 1)
    field(dialog, "Reason").fill("The draft is ready for review.")
    dialog.get_by_role("button", name="Send for approval", exact=True).click()
    expect(dialog).to_contain_text("changed after you opened", timeout=15000)
    from documents.models import Version

    assert Version.objects.get(document=document).state == "draft"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_documents_fit_a_phone_in_both_themes(page: Page, demo, theme):
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme=theme)
    sign_in(page, "demo_technical", demo.password)
    page.goto("/documents/")
    expect(page.locator("table.vr-table tbody tr").first).to_be_visible()
    no_sideways_scroll(page)
    # The list rows stack: a row's cells sit one under another, not side by side.
    cells = page.locator("table.vr-table tbody tr").first.locator("th, td")
    first, second = cells.nth(0).bounding_box(), cells.nth(1).bounding_box()
    assert second["y"] >= first["y"] + first["height"] - 1, "the list row does not stack"
    page.get_by_role("link", name="SOP-CHEM-012", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("SOP-CHEM-012")
    no_sideways_scroll(page)
    # The approver's primary action is on the first screen, within reach of a thumb.
    approve = action(page, "Approve version")
    expect(approve).to_be_visible()
    box = approve.bounding_box()
    assert box["height"] >= 44
    assert box["y"] + box["height"] <= NARROW["height"], "the primary action is below the fold"
    approve.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    sign = dialog.get_by_role("button", name="Sign approval", exact=True)
    sign.scroll_into_view_if_needed()
    bounds = sign.bounding_box()
    assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= NARROW["width"] + 1
    no_sideways_scroll(page)


def test_the_module_off_hides_the_item_and_answers_not_found(page: Page, demo):
    from accounts.models import User
    from core import modules
    from core.models import LabModule

    switch_module = LabModule.objects.get(key="documents")
    modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key="documents",
        enabled=False,
        expected_revision=switch_module.revision,
        reason="Synthetic check: the laboratory pauses the module.",
    )
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/")
    expect_no_staff_link(page, "Controlled documents")
    assert page.goto("/documents/").status == 404
