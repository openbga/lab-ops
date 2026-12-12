"""Independent operator journeys for files on a synthetic quality record."""

import re

import pytest
from conftest import NARROW
from helpers import field, sign_in
from playwright.sync_api import expect
from test_kept_typing_nonconformance import STAFF, open_in_dialog, record, signed_out_by_inactivity
from test_nonconformance_files import file_row, owned_record

from attachments.inspection import inspect_bytes
from nonconformance import services
from nonconformance.models import FileDownload, RecordFile

pytestmark = pytest.mark.django_db(transaction=True)

NAME = "review-instrument-log.txt"
DATA = b"Instrument check in range at 08:30.\n"
DESCRIPTION = "Instrument check for the morning shift"
REASON = "A later reading corrected this log."
UPLOAD = {"name": NAME, "mimeType": "text/plain", "buffer": DATA}


def fits(page, surface):
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
    ), surface


def download(page, link, stored):
    with page.expect_download() as received:
        link.click()
    assert received.value.suggested_filename == stored.download_name
    assert received.value.path().read_bytes() == DATA


@pytest.mark.parametrize("surface", ["dialog", "page"])
def test_file_lifecycle_at_each_width_and_theme(page, demo, view, surface):
    nc = owned_record()
    url = f"/quality/nonconformances/{nc.pk}/"
    # Leave theme support running for full-page checks in dark mode. The shared form
    # enhancement is the only resource withheld. A separate test uses no script at all.
    if surface == "page":
        page.route(
            "**/js/form-dialog.js",
            lambda route: route.fulfill(content_type="application/javascript", body=""),
        )
    sign_in(page, "demo_supervisor", demo.password)
    assert page.goto(url).status == 200
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    history = page.locator(".vr-history-item")
    page.get_by_role("link", name="Who downloaded its files").click()
    expect(page.get_by_text("No downloads yet", exact=True)).to_be_visible()
    page.get_by_role("link", name=f"Back to {nc.number}").click()

    def form(title):
        scope = page.get_by_role("dialog") if surface == "dialog" else page.get_by_role("main")
        expect(scope.get_by_role("button", name=title, exact=True)).to_be_visible()
        if surface == "page":
            expect(page.locator("#vr-form-dialog")).to_be_hidden()
        fits(page, title)
        return scope

    page.get_by_role("link", name="Add files").click()
    adding = form("Add files")
    expect(adding.get_by_text(re.compile("Do not add a file that names a patient"))).to_be_visible()
    expect(adding.get_by_text("Add photos or files", exact=True)).to_be_visible()
    adding.locator("input[type=file]").set_input_files(UPLOAD)
    expect(adding.get_by_role("button", name=f"Remove {NAME}")).to_be_visible()
    field(adding, "Description").fill(DESCRIPTION)
    adding.locator("[name=reason]").fill("Record the supporting evidence.")
    adding.get_by_role("button", name="Add files", exact=True).click()

    row = file_row(page, NAME)
    expect(row).to_contain_text(DESCRIPTION)
    expect(row).to_contain_text("Not scanned")
    expect(history.filter(has_text=NAME).filter(has_text="File added")).to_have_count(1)
    stored = RecordFile.objects.get(nonconformance=nc, original_name=NAME)
    link = row.get_by_role("link", name=f"{NAME} (download)", exact=True)
    download(page, link, stored)
    row.get_by_role("link", name=f"Withdraw {NAME}").click()
    removing = form("Withdraw file")
    expect(removing.get_by_text(NAME, exact=True)).to_be_visible()
    expect(removing.get_by_text(DESCRIPTION, exact=True)).to_be_visible()
    field(removing, "Reason").fill(REASON)
    removing.get_by_role("button", name="Withdraw file", exact=True).click()

    expect(row).to_contain_text(REASON)
    expect(row.get_by_role("link", name=f"Withdraw {NAME}")).to_have_count(0)
    expect(file_row(page, "specimen-refrigerator-temperature-log.pdf")).not_to_contain_text(
        "Withdrawn"
    )
    expect(history.filter(has_text="File withdrawn").filter(has_text=NAME)).to_contain_text(REASON)
    fits(page, "Files with both a current and a withdrawn file")
    download(page, link, stored)

    page.get_by_role("link", name="Who downloaded its files").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(nc.number)
    refs = list(
        FileDownload.objects.filter(file=stored)
        .order_by("-id")
        .values_list("request_ref", flat=True)
    )
    assert len(refs) == len(set(refs)) == 2
    rows = page.locator("table[aria-labelledby=downloads-heading] tbody tr")
    expect(rows).to_have_count(2)
    for index, ref in enumerate(refs):
        for value in (NAME, "Withdrawn", "demo_supervisor", ref):
            expect(rows.nth(index)).to_contain_text(value)
    fits(page, "Download history")
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_both_forms_submit_on_their_own_page_with_script_disabled(page, demo):
    nc = owned_record()
    page.set_viewport_size(NARROW)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    page.get_by_role("link", name="Add files").click()
    expect(page).to_have_url(re.compile(r"/files/new/$"))
    page.locator("input[type=file]").set_input_files(UPLOAD)
    field(page, "Description").fill(DESCRIPTION)
    page.locator("[name=reason]").fill("Record the supporting evidence.")
    page.get_by_role("button", name="Add files", exact=True).click()
    row = file_row(page, NAME)
    expect(row).to_contain_text(DESCRIPTION)
    row.get_by_role("link", name=f"Withdraw {NAME}").click()
    expect(page).to_have_url(re.compile(r"/withdraw/$"))
    field(page, "Reason").fill(REASON)
    page.get_by_role("button", name="Withdraw file", exact=True).click()
    expect(row).to_contain_text(REASON)


def test_session_limit_restores_description_then_accepts_reselected_file(page, demo):
    nc = record()
    adding = open_in_dialog(page, demo, "Add files", "Add files")
    adding.locator("input[type=file]").set_input_files(UPLOAD)
    field(adding, "Description").fill(DESCRIPTION)
    signed_out_by_inactivity(page)
    sign_in(page, STAFF, demo.password, visit=False)
    expect(page).to_have_url(re.compile(rf"/{nc.pk}/files/new/$"))
    expect(field(page, "Description")).to_have_value(DESCRIPTION)
    notice = page.locator("[data-vr-kept-notice]")
    expect(notice).to_contain_text("Files you had chosen were not kept")
    picker = page.locator("input[type=file]")
    expect(picker).to_have_value("")
    assert not RecordFile.objects.filter(nonconformance=nc, original_name=NAME).exists()
    picker.set_input_files(UPLOAD)
    page.locator("[name=reason]").fill("Record the supporting evidence.")
    page.get_by_role("button", name="Add files", exact=True).click()
    expect(file_row(page, NAME)).to_contain_text(DESCRIPTION)


def test_long_unbroken_description_fits_the_files_table(page, demo):
    """A 160-character instrument reference fits the 200-character description field."""
    nc = owned_record()
    services.add_files(
        reason="Support the investigation with evidence.",
        actor=nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        files=[inspect_bytes(NAME, DATA)],
        description="instrument" * 16,
    )
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    table = page.locator("table[aria-labelledby=files-heading]")
    expect(file_row(page, NAME)).to_contain_text("instrument" * 16)
    overflows = {}
    for width in (1280, 1366, 1440):
        page.set_viewport_size({"width": width, "height": 860})
        table_width, card_width = table.evaluate(
            "el => [el.parentElement.scrollWidth, el.parentElement.clientWidth]"
        )
        if table_width > card_width + 1:
            overflows[width] = (table_width, card_width)
    assert not overflows, overflows


def test_long_filename_fits_record_history_on_a_phone(page, demo):
    """An instrument supplies an unbroken filename that fits the upload name field."""
    nc = owned_record()
    name = "instrument" * 16 + ".txt"
    services.add_files(
        reason="Support the investigation with evidence.",
        actor=nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        files=[inspect_bytes(name, DATA)],
        description=DESCRIPTION,
    )
    page.set_viewport_size(NARROW)
    sign_in(page, "demo_technical", demo.password)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    entry = page.locator(".vr-history-item").filter(has_text=name)
    expect(entry).to_contain_text("File added")
    widths = entry.evaluate(
        "el => [el.scrollWidth, el.clientWidth, document.documentElement.scrollWidth, innerWidth]"
    )
    item_width, available, page_width, viewport = widths
    assert item_width <= available + 1 and page_width <= viewport + 1, widths


def test_refused_batch_can_be_retried_with_the_valid_file_and_description(page, demo):
    nc = owned_record()
    sign_in(page, "demo_technical", demo.password)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    page.get_by_role("link", name="Add files").click()
    form = page.get_by_role("dialog")
    picker = form.locator("input[type=file]")
    unrecognised = {"name": "review-drawing.png", "mimeType": "image/png", "buffer": DATA}
    picker.set_input_files([UPLOAD, unrecognised])
    field(form, "Description").fill(DESCRIPTION)
    reason = "Keep the supporting report with the record."
    field(form, "Reason").fill(reason)
    submit = form.get_by_role("button", name="Add files", exact=True)
    submit.click()
    retry = form.locator("[data-vr-files-retry]")
    expect(retry).to_contain_text(NAME)
    expect(retry).to_contain_text(unrecognised["name"])
    expect(picker).to_have_value("")
    expect(field(form, "Description")).to_have_value(DESCRIPTION)
    expect(field(form, "Reason")).to_have_value(reason)
    assert not RecordFile.objects.filter(nonconformance=nc, description=DESCRIPTION).exists()
    picker.set_input_files(UPLOAD)
    retry.get_by_label("Leave out any listed files I do not choose again").check()
    submit.click()
    expect(file_row(page, NAME)).to_contain_text(DESCRIPTION)
    expect(file_row(page, unrecognised["name"])).to_have_count(0)
