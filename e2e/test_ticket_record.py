"""Export one ticket through its staff page on desktop and phone."""

# ruff: noqa: F811 - shared request-form fixtures
import re
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import Page, expect

from attachments.inspection import inspect_bytes
from attachments.services import add_entry_with_files
from core.models import AuditEvent, RevealConfirmationRule
from links.models import ExternalSystem
from links.services import add_link
from request_forms.services import correct_values
from request_forms.tests.conftest import (  # noqa: F401
    PASSWORD,
    capable,
    catalog,
    definition_of,
    group,
    logistics,
    make_user,
    pickup,
    pickup_category,
)
from request_forms.tests.test_values import current, staff_raise

pytestmark = pytest.mark.django_db(transaction=True)

SUBJECT = "Check a pickup handoff"
INTERNAL_NOTE = "Keep the empty coolers at reception."
LONG_REFERENCE = "SyntheticPickupReference" * 10
FILE_NAME = "SyntheticHandoffChecklist" * 6 + ".txt"
FILE_BYTES = b"Handoff checklist\nSet out two empty coolers.\n"
PATIENT_VALUE = "SYNTHETIC-CURRENT-8221"
EARLIER_VALUE = "SYNTHETIC-EARLIER-9732"
PATIENT_CORRECTION_NOTE = "Synthetic restricted correction note"
PERSON_KEY = "SYNTHETIC-PERSON-04578"
EXPORT_ACTION = "request.record_exported"
NO_HORIZONTAL_SCROLL = "document.documentElement.scrollWidth <= innerWidth"


@pytest.fixture
def ticket(capable, pickup):
    ticket = staff_raise(
        capable,
        pickup,
        {"count": 2, "tracking": "Example route 7", "patient": EARLIER_VALUE},
        subject=SUBJECT,
        first_entry_body=f"{INTERNAL_NOTE}\nReference {LONG_REFERENCE}",
    )
    correct_values(
        actor=capable,
        request=ticket,
        expected_definition=definition_of(pickup),
        values={"patient": PATIENT_VALUE},
        expected={"patient": current(ticket)["patient"].pk},
        reason="",
        reason_code="typing",
        patient_note=PATIENT_CORRECTION_NOTE,
    )
    add_link(
        actor=capable,
        system=ExternalSystem.objects.create(key="example-lis", name="Example LIS"),
        record_type="patient",
        identifier=PERSON_KEY,
        request_id=ticket.pk,
    )
    ticket.refresh_from_db()
    add_entry_with_files(
        actor=capable,
        request=ticket,
        kind="note",
        body="Checklist attached.",
        expected_revision=ticket.revision,
        files=[inspect_bytes(FILE_NAME, FILE_BYTES)],
    )
    return ticket


def open_export(page, ticket):
    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    page.get_by_role("button", name="More", exact=True).press("Enter")
    page.get_by_role("link", name="Export ticket", exact=True).press("Enter")
    expect(page.get_by_role("heading", name="Export ticket", level=1)).to_be_visible()


def check_layout(page, view, request, name, *, full_page=False):
    for width in (360, 430) if view.phone else (1280,):
        page.set_viewport_size({"width": width, "height": 880})
        assert page.evaluate(NO_HORIZONTAL_SCROLL), (name, width, view.theme)
        if output := request.config.getoption("--screenshots-dir"):
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=directory / f"ticket-record-{name}-{width}-{view.theme}.png",
                full_page=full_page,
            )


def assert_protection(report, *, include_patient):
    assert EARLIER_VALUE not in report
    assert PATIENT_CORRECTION_NOTE not in report
    for value in (PATIENT_VALUE, PERSON_KEY):
        assert (value in report) == include_patient


def download_report(page, ticket, *, include_patient):
    with page.expect_download() as pending:
        page.get_by_role("button", name="Download ZIP", exact=True).press("Enter")
    download = pending.value
    assert download.suggested_filename.startswith(ticket.number)
    assert download.suggested_filename.endswith(".zip")
    with ZipFile(download.path()) as bundle:
        paths = set(bundle.namelist())
        attachments = paths - {"record.html", "record.css", "SHA256SUMS"}
        assert len(attachments) == 1
        (path,) = attachments
        assert re.fullmatch(r"files/[^/]+\.txt", path) and FILE_NAME not in path
        assert bundle.read(path) == FILE_BYTES
        sums = {
            name: checksum
            for checksum, name in (
                line.split(maxsplit=1) for line in bundle.read("SHA256SUMS").decode().splitlines()
            )
        }
        assert sums == {
            name: sha256(bundle.read(name)).hexdigest() for name in paths - {"SHA256SUMS"}
        }
        report = bundle.read("record.html").decode()
        for text in (ticket.number, SUBJECT, INTERNAL_NOTE, FILE_NAME, path, "record.css"):
            assert text in report
        assert bundle.read("record.css")
        assert_protection(report, include_patient=include_patient)


def open_printable(page, ticket, *, include_patient):
    with page.expect_navigation() as navigation:
        page.get_by_role("button", name="Printable record", exact=True).press("Enter")
    response = navigation.value
    assert response.ok and response.request.method == "POST"
    assert "no-store" in response.headers["cache-control"]
    expect(page.get_by_role("heading", level=1)).to_contain_text(ticket.number)
    for heading in (
        "Ticket details",
        "Conversation and timeline",
        "Form answers",
        "Form history",
        "Files",
        "Audit history",
    ):
        expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
    for text in (INTERNAL_NOTE, LONG_REFERENCE, FILE_NAME, "Example route 7"):
        expect(page.get_by_role("main")).to_contain_text(text)
    expect(page.get_by_role("heading", name="Patient information", exact=True)).to_have_count(
        int(include_patient)
    )
    assert_protection(page.content(), include_patient=include_patient)
    assert page.evaluate("Array.from(document.styleSheets).some(s => /ticket-record/.test(s.href))")


def test_staff_downloads_and_prints_a_ticket_record(
    page: Page, view: View, request, capable, ticket
):
    sign_in(page, capable.username, PASSWORD)
    open_export(page, ticket)
    main = page.get_by_role("main")
    expect(main.get_by_text("Review before sharing", exact=True)).to_be_visible()
    expect(
        main.get_by_text(
            "Check the text, filenames and files for personal information.", exact=False
        )
    ).to_contain_text("includes internal notes")
    check_layout(page, view, request, "export")

    help_button = page.get_by_role("button", name="Help", exact=True).first
    help_button.press("Enter")
    drawer = page.get_by_role("dialog", name="Page documentation")
    help_title = drawer.get_by_role("heading", name="Export ticket", exact=True)
    expect(help_title).to_be_focused()
    check_layout(page, view, request, "help")
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    expect(help_button).to_be_focused()

    patient_option = page.get_by_role("checkbox", name="Include patient information", exact=True)
    expect(patient_option).not_to_be_checked()
    download_report(page, ticket, include_patient=False)
    expect(patient_option).not_to_be_checked()
    open_printable(page, ticket, include_patient=False)
    check_layout(page, view, request, "printable", full_page=True)
    page.emulate_media(media="print")
    check_layout(page, view, request, "print-layout")
    page.emulate_media(media="screen")

    open_export(page, ticket)
    patient_option.press("Space")
    expect(patient_option).to_be_checked()
    download_report(page, ticket, include_patient=True)
    open_printable(page, ticket, include_patient=True)
    assert page.evaluate(NO_HORIZONTAL_SCROLL)
    page.go_back()
    expect(page.get_by_role("heading", name="Export ticket", level=1)).to_be_visible()
    expect(patient_option).not_to_be_checked()
    assert AuditEvent.objects.filter(action=EXPORT_ACTION, actor=capable).count() == 4
    assert not page.console_errors


@pytest.mark.confirmation
def test_confirming_patient_access_returns_to_export_without_creating_a_record(
    page, capable, ticket
):
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    sign_in(page, capable.username, PASSWORD)
    open_export(page, ticket)
    patient_option = page.get_by_role("checkbox", name="Include patient information", exact=True)
    patient_option.check()
    page.get_by_role("button", name="Printable record", exact=True).press("Enter")
    expect(page.get_by_role("heading", name="Confirm it is you", level=1)).to_be_visible()
    field(page, "Your password").fill(PASSWORD)
    page.get_by_role("button", name="Confirm", exact=True).press("Enter")
    expect(page.get_by_role("heading", name="Export ticket", level=1)).to_be_visible()
    expect(patient_option).not_to_be_checked()
    assert not AuditEvent.objects.filter(action=EXPORT_ACTION).exists()
    patient_option.check()
    open_printable(page, ticket, include_patient=True)
