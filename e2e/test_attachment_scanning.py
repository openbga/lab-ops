"""Staff and portal attachment status from upload through withdrawal in Chromium."""

import re
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, pick, sign_in
from playwright.sync_api import expect

from accounts.models import User
from attachments import scan_job
from attachments.models import Attachment
from clients.models import Client, PortalAccess
from desk.models import ServiceRequest

pytestmark = pytest.mark.django_db(transaction=True)

SUBJECT = "Check the collection desk hours"
CLIENT_NAME = "ExampleCollectionDeskWeekdayOpeningHoursAndDirections.txt"
CLIENT_TEXT = b"Example opening hours from the collection desk.\n"
STAFF_NAME = "reception-hours.txt"
STAFF_TEXT = b"Reception opens at nine.\n"
UNSCANNED_NAME = "entrance-directions.txt"
UNSCANNED_TEXT = b"Use the west entrance.\n"
QUARANTINE = "Quarantined. The scanner detected a threat."


def choose_file(form, name, data, *, hint):
    picker = form.locator("input[type=file]")
    expect(picker).to_have_accessible_description(re.compile(re.escape(hint)))
    with form.page.expect_file_chooser() as chooser:
        picker.press("Enter")
    chooser.value.set_files({"name": name, "mimeType": "text/plain", "buffer": data})
    expect(form.locator(".vr-files-item")).to_contain_text(name)


def file_row(page, name):
    filename = page.locator(".vr-entry-file-name").filter(has_text=name)
    return page.locator(".vr-entry-file").filter(has=filename)


def file_link(row, name):
    return row.get_by_role("link", name=f"{name} (download)", exact=True)


def expect_held(page, name, status, attachment):
    row = file_row(page, name)
    expect(row).to_be_visible()
    expect(row).to_contain_text(status)
    expect(file_link(row, name)).to_have_count(0)
    assert page.request.get(reverse("attachments:download", args=[attachment.pk])).status == 403


def expect_download(page, name, status, attachment, data):
    row = file_row(page, name)
    expect(row).to_contain_text(status)
    with page.expect_download() as download:
        file_link(row, name).press("Enter")
    assert download.value.suggested_filename == attachment.download_name
    assert download.value.path().read_bytes() == data


def check_layout(page, pytestconfig, audience):
    row = file_row(page, CLIENT_NAME)
    conversation = page.get_by_role("heading", name="Conversation", exact=True)
    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme)
        expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
        for width in (360, 430, 1280):
            page.set_viewport_size({"width": width, "height": 880})
            conversation.evaluate("heading => heading.scrollIntoView({block: 'start'})")
            row.evaluate(
                """file => {
                    const inset = parseFloat(getComputedStyle(document.documentElement)
                        .scrollPaddingBottom);
                    if (file.getBoundingClientRect().bottom > innerHeight - inset) {
                        file.scrollIntoView({block: 'end'});
                    }
                }"""
            )
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                audience,
                width,
                theme,
            )
            assert row.evaluate("row => row.scrollWidth <= row.clientWidth")
            if output := pytestconfig.getoption("--screenshots-dir"):
                directory = Path(output)
                directory.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=directory / f"attachment-scan-{audience}-{width}-{theme}.png")


def test_attachment_status_and_withdrawal(page, demo, settings, monkeypatch, pytestconfig):
    clinic = Client.objects.get(account_number="EXCLIN")
    PortalAccess.objects.update_or_create(
        user=User.objects.get(username="demo_client"),
        defaults={"client": clinic, "whole_organization": True},
    )
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    monkeypatch.setattr("attachments.clamd.scan", lambda data: data != CLIENT_TEXT)
    scan_hint = "Files stay unavailable until they pass a scan."

    page.set_viewport_size({"width": 360, "height": 880})
    sign_in(page, "demo_client", demo.password)
    page.goto(reverse("portal:request-create"))
    form = page.locator("form.vr-form")
    pick(field(form, "What is it about?"), index=1)
    if form.locator("select[name=site]").count():
        pick(field(form, "Site"), index=1)
    field(form, "Subject").fill(SUBJECT)
    field(form, "Description").fill("Here are the example opening hours.")
    choose_file(form, CLIENT_NAME, CLIENT_TEXT, hint=scan_hint)
    form.get_by_role("button", name="Send", exact=True).press("Enter")
    expect(page.get_by_text("It is now with the laboratory.")).to_be_visible()
    ticket = ServiceRequest.objects.get(subject=SUBJECT)
    portal_url = reverse("portal:request-detail", args=[ticket.number])
    staff_url = reverse("desk:request-detail", args=[ticket.pk])
    client_file = Attachment.objects.get(request=ticket, original_name=CLIENT_NAME)
    expect_held(page, CLIENT_NAME, "Awaiting scan", client_file)

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(staff_url)
    expect_held(page, CLIENT_NAME, "Awaiting scan", client_file)
    composer = page.locator("#composer")
    composer.get_by_label("Reply").check()
    composer.get_by_label("Message").fill("Here are the example reception hours.")
    choose_file(composer, STAFF_NAME, STAFF_TEXT, hint=scan_hint)
    composer.get_by_role("button", name="Send", exact=True).press("Enter")
    expect(file_row(page, STAFF_NAME)).to_contain_text("Awaiting scan")
    staff_file = Attachment.objects.get(request=ticket, original_name=STAFF_NAME)
    expect_held(page, STAFF_NAME, "Awaiting scan", staff_file)

    scan_job.run(timezone.now())
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    page.reload()
    expect_held(page, CLIENT_NAME, QUARANTINE, client_file)
    expect_download(page, STAFF_NAME, "Scanned (clean)", staff_file, STAFF_TEXT)

    help_button = page.get_by_role("button", name="Help", exact=True)
    help_button.press("Enter")
    help_drawer = page.get_by_role("dialog", name="Page documentation")
    expect(help_drawer).to_contain_text("Awaiting scan")
    expect(help_drawer).to_contain_text("Quarantined")
    page.keyboard.press("Escape")
    expect(help_drawer).to_be_hidden()
    expect(help_button).to_be_focused()

    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    page.goto(portal_url)
    expect_held(page, CLIENT_NAME, QUARANTINE, client_file)
    expect_download(page, STAFF_NAME, "Scanned (clean)", staff_file, STAFF_TEXT)
    reply = page.locator("form.vr-form")
    field(reply, "Your reply").fill("The west entrance directions are attached.")
    choose_file(reply, UNSCANNED_NAME, UNSCANNED_TEXT, hint="Files are not scanned for viruses.")
    reply.get_by_role("button", name="Send reply", exact=True).press("Enter")
    expect(page.get_by_text("Reply sent to the laboratory.")).to_be_visible()
    unscanned = Attachment.objects.get(request=ticket, original_name=UNSCANNED_NAME)
    expect_download(page, UNSCANNED_NAME, "Not scanned", unscanned, UNSCANNED_TEXT)
    check_layout(page, pytestconfig, "portal")

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(staff_url)
    expect(file_row(page, UNSCANNED_NAME)).to_contain_text("Not scanned")
    check_layout(page, pytestconfig, "staff")
    page.set_viewport_size({"width": 360, "height": 880})
    row = file_row(page, CLIENT_NAME)
    row.get_by_role("link", name=f"Withdraw file {CLIENT_NAME}", exact=True).press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_contain_text(QUARANTINE)
    field(dialog, "Reason for withdrawal").fill("Example note attached to the wrong ticket.")
    dialog.get_by_role("button", name="Withdraw file", exact=True).press("Enter")
    expect(page.get_by_text("File withdrawn. Clients no longer reach it.")).to_be_visible()
    expect(row).to_contain_text("Withdrawn")
    expect(row).to_contain_text("Example note attached to the wrong ticket.")
    expect_held(page, CLIENT_NAME, QUARANTINE, client_file)

    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    page.goto(portal_url)
    expect(file_row(page, CLIENT_NAME)).to_have_count(0)
    assert page.request.get(reverse("attachments:download", args=[client_file.pk])).status == 404
    assert not page.console_errors
