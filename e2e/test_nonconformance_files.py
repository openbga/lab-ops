"""Files on a nonconformance in the browser, on the demonstration laboratory: the owner adds a
file in the form dialog and downloads it, a supervisor withdraws it, who sees what, and a form
opened before the record changed."""

import re

import pytest
from conftest import NARROW, Lab, View
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

from nonconformance.models import RecordFile, Status

pytestmark = pytest.mark.django_db(transaction=True)

CONTENT = b"Synthetic log: door closed at 18:00, 4.4 C.\n"
DESCRIPTION = "Synthetic temperature log for the night"


def owned_record(username="demo_technical"):
    """An open record the account owns (the seeded refrigerator record for the technician)."""
    from nonconformance.models import Nonconformance

    return (
        Nonconformance.objects.filter(owner__username=username)
        .exclude(status=Status.CLOSED)
        .order_by("pk")
        .first()
    )


def add_file(nc, name="synthetic-note.txt"):
    """A file added through the service, as the owner."""
    from attachments.inspection import inspect_bytes
    from nonconformance import services

    nc.refresh_from_db()
    services.add_files(
        reason="Support the investigation with evidence.",
        actor=nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        description=DESCRIPTION,
        files=[inspect_bytes(name, CONTENT)],
    )
    return RecordFile.objects.filter(nonconformance=nc, original_name=name).get()


def files_panel(page: Page):
    return page.locator("section, div").filter(has=page.locator("#files-heading")).last


def file_row(page: Page, name: str):
    return page.locator("table[aria-labelledby=files-heading] tbody tr").filter(has_text=name)


def test_the_owner_adds_a_file_and_downloads_it(page: Page, demo: Lab, view: View):
    nc = owned_record()
    sign_in(page, "demo_technical", demo.password)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    expect(page.locator("#files-heading")).to_be_visible()
    page.get_by_role("link", name="Add files").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    chosen = {"name": "synthetic-log.txt", "mimeType": "text/plain", "buffer": CONTENT}
    dialog.locator("input[type=file]").set_input_files(chosen)
    # Nothing is saved without a description; the browser clears a file input on a refusal, so
    # the file is chosen again.
    dialog.get_by_role("button", name="Add files", exact=True).click()
    expect(dialog).to_contain_text("This field is required.")
    assert not RecordFile.objects.filter(original_name="synthetic-log.txt").exists()
    dialog.locator("input[type=file]").set_input_files(chosen)
    field(dialog, "Description").fill(DESCRIPTION)
    dialog.locator("[name=reason]").fill("Record the supporting evidence.")
    dialog.get_by_role("button", name="Add files", exact=True).click()
    expect(page.get_by_text("Saved to the record's files.")).to_be_visible()
    row = file_row(page, "synthetic-log.txt")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Not scanned")
    expect(row).to_contain_text(DESCRIPTION)
    expect(row).to_contain_text(re.compile(r"Added \d{4}-\d{2}-\d{2} by|\d{4}-\d{2}-\d{2} by"))
    if view.phone:
        page.get_by_role("button", name="On this page").click()
        expect(page.get_by_role("dialog", name="On this page")).to_be_focused()
    expect(page.get_by_role("link", name=re.compile(r"^Files \(\d+\)"))).to_have_count(1)
    if view.phone:
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog", name="On this page")).to_be_hidden()
        expect(page.get_by_role("button", name="On this page")).to_be_focused()
    stored = RecordFile.objects.get(nonconformance=nc, original_name="synthetic-log.txt")
    assert stored.added_by.username == "demo_technical"
    with page.expect_download() as download:
        row.get_by_role("link", name=re.compile("^synthetic-log.txt")).click()
    assert download.value.suggested_filename == f"{nc.number}-file-{stored.pk}.txt"
    assert page.url.endswith(f"/quality/nonconformances/{nc.pk}/")
    if view.phone:
        problems = []
        check(page, "record page with files", problems)
        assert not problems, "\n".join(problems)
    assert page.console_errors == []


def test_a_supervisor_withdraws_a_file_on_a_phone(page: Page, demo: Lab):
    nc = owned_record()
    record_file = add_file(nc)
    page.set_viewport_size(NARROW)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    row = file_row(page, record_file.original_name)
    row.get_by_role("link", name=re.compile("^Withdraw")).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    submit = dialog.get_by_role("button", name="Withdraw file", exact=True)
    submit.click()
    expect(dialog).to_contain_text("required")
    problems = []
    check(page, "withdraw dialog", problems)
    assert not problems, "\n".join(problems)
    field(dialog, "Reason").fill("Synthetic: uploaded to the wrong record.")
    submit.click()
    expect(page.get_by_text("File withdrawn.")).to_be_visible()
    expect(row).to_contain_text("Withdrawn")
    expect(row).to_contain_text("Synthetic: uploaded to the wrong record.")
    expect(row.get_by_role("link", name=re.compile("^Withdraw"))).to_have_count(0)
    # A supervisor still has the download link.
    expect(row.get_by_role("link", name=re.compile(f"^{record_file.original_name}"))).to_have_count(
        1
    )
    record_file.refresh_from_db()
    assert record_file.withdrawn_at is not None
    check(page, "record page, withdrawn file", problems)
    assert not problems, "\n".join(problems)

    # Another staff member sees the name, with no link and no way to withdraw it.
    page.context.clear_cookies()  # the account menu is in the drawer on a phone
    sign_in(page, "demo_technical", demo.password)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    row = file_row(page, record_file.original_name)
    expect(row).to_contain_text("Withdrawn")
    expect(row).to_contain_text("Synthetic: uploaded to the wrong record.")
    expect(row.get_by_role("link")).to_have_count(0)
    # Its bytes are refused to them too.
    url = f"/quality/nonconformances/{nc.pk}/files/{record_file.pk}/"
    assert page.request.get(url).status == 403


def test_who_is_offered_add_files(page: Page, demo: Lab):
    from nonconformance.models import Nonconformance

    nc = owned_record("demo_technical")
    closed = Nonconformance.objects.filter(status=Status.CLOSED).first()
    assert closed is not None
    sign_in(page, "demo_client_services", demo.password)
    # Neither the owner nor a supervisor: the panel is there, the button is not.
    assert nc.owner.username != "demo_client_services"
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    expect(page.locator("#files-heading")).to_be_visible()
    expect(page.get_by_role("link", name="Add files")).to_have_count(0)
    # The address is refused too.
    assert page.goto(f"/quality/nonconformances/{nc.pk}/files/new/").status == 403

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/quality/nonconformances/{closed.pk}/")
    expect(page.locator("#files-heading")).to_be_visible()
    expect(page.get_by_role("link", name="Add files")).to_have_count(0)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    expect(page.get_by_role("link", name="Add files")).to_have_count(1)


def test_a_form_open_before_a_change_is_refused_as_stale(page: Page, demo: Lab):
    from nonconformance.models import Nonconformance

    nc = owned_record()
    sign_in(page, "demo_technical", demo.password)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    page.get_by_role("link", name="Add files").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    dialog.locator("input[type=file]").set_input_files(
        {"name": "synthetic-stale.txt", "mimeType": "text/plain", "buffer": CONTENT}
    )
    field(dialog, "Description").fill(DESCRIPTION)
    Nonconformance.objects.filter(pk=nc.pk).update(revision=nc.revision + 1)
    dialog.locator("[name=reason]").fill("Record the supporting evidence.")
    dialog.get_by_role("button", name="Add files", exact=True).click()
    expect(dialog).to_contain_text("This nonconformance changed after you opened it")
    expect(field(dialog, "Description")).to_have_value(DESCRIPTION)
    assert not RecordFile.objects.filter(original_name="synthetic-stale.txt").exists()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_supervisor_sees_who_downloaded_the_files(page: Page, demo: Lab, theme):
    nc = owned_record()
    record_file = add_file(nc)
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme=theme)
    record_url = f"/quality/nonconformances/{nc.pk}/"
    downloads_url = f"{record_url}files/downloads/"

    # A staff member who is not a supervisor downloads the file; they are offered no history of
    # downloads and the address is refused.
    sign_in(page, "demo_technical", demo.password)
    page.goto(record_url)
    with page.expect_download():
        file_row(page, record_file.original_name).get_by_role(
            "link", name=re.compile(f"^{record_file.original_name}")
        ).click()
    expect(page.get_by_role("link", name="Who downloaded its files")).to_have_count(0)
    assert page.request.get(downloads_url).status == 403

    # The supervisor follows the link from the Files panel and reads who, what and the request ID.
    page.context.clear_cookies()  # the account menu is in the drawer on a phone
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(record_url)
    page.get_by_role("link", name="Who downloaded its files").click()
    expect(page).to_have_url(re.compile(re.escape(downloads_url) + "$"))
    expect(page.get_by_role("heading", level=1)).to_have_text(
        f"Who downloaded the files of {nc.number}"
    )
    rows = page.locator("table[aria-labelledby=downloads-heading] tbody tr")
    row = rows.filter(has_text="demo_technical")
    expect(row).to_have_count(1)
    expect(row).to_contain_text(record_file.original_name)
    expect(row.locator("code.vr-request-id")).to_have_text(re.compile(r"\S+"))
    problems = []
    check(page, "who downloaded", problems)
    assert not problems, "\n".join(problems)
    assert page.console_errors == []
