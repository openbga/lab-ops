"""What an internal audit examined, in the browser: an auditor who has made their statement lists a
ticket, a nonconformance, a controlled document and a record in another system by number, and adds
files, through the form dialog (phone and desktop, light and dark, no sideways scroll); removes a
record with a reason; a supervisor withdraws a file and reads who downloaded; a reader sees only the
tickets they may open; the report lists both under "What you sign"."""

import re

import pytest
from conftest import NARROW, Lab, View
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect

from documents.sample import text_pdf

pytestmark = pytest.mark.django_db(transaction=True)

NOTE = "Synthetic: looked at the log for the week."
FILE_NAME = "synthetic-balance-log.pdf"
FILE_DESCRIPTION = "Synthetic balance log, March, pages 4 to 6"
RECORD_ID = "ORD-TEST-000777"
RECORD_LABEL = "Synthetic examined order"
# The demonstration audit in progress already lists the glucose procedure and a refrigerator file.
DOCUMENT_NUMBER = "POL-PRIV-001"
PDF = text_pdf(["Synthetic balance log, March"])


def sign_in_fresh(page: Page, username: str, demo: Lab):
    page.wait_for_load_state("networkidle")
    page.context.clear_cookies()
    sign_in(page, username, demo.password)


def dialog_of(page: Page):
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    return dialog


def no_sideways_scroll(page: Page, where: str):
    page.wait_for_load_state("networkidle")
    sizes = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert sizes[0] <= sizes[1], f"{where}: page scrolls sideways ({sizes[0]} > {sizes[1]})"


def audit_in_progress():
    """The demonstration's audit in progress, with its lead (the supervisor) having made their
    statement."""
    from accounts.models import User
    from internal_audits import services
    from internal_audits.models import Audit, AuditStatus

    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    row = services.auditor_row(lead, audit)
    assert row is not None and row.is_lead
    if row.stated_at is None:
        services.state_independence(
            actor=lead,
            audit=audit,
            expected_revision=audit.revision,
            reason="The work selected is outside my responsibilities.",
        )
    return Audit.objects.get(pk=audit.pk)


def readable_ticket(username="demo_supervisor", *, restricted=False, hidden_from=None):
    from accounts.models import User
    from desk.selectors import staff_requests

    tickets = staff_requests(User.objects.get(username=username)).filter(
        category__is_restricted=restricted
    )
    if hidden_from:
        tickets = tickets.exclude(pk__in=staff_requests(User.objects.get(username=hidden_from)))
    ticket = tickets.order_by("pk").first()
    assert ticket is not None
    return ticket


def examine(audit, kind, **values):
    from accounts.models import User
    from internal_audits import services
    from internal_audits.models import Audit

    lead = User.objects.get(username="demo_supervisor")
    current = Audit.objects.get(pk=audit.pk)
    return services.add_examined(
        actor=lead,
        audit=current,
        expected_revision=current.revision,
        kind=kind,
        **values,
        reason="Support the audit conclusions.",
    )


def add_file(audit, name=FILE_NAME):
    from accounts.models import User
    from attachments.inspection import inspect_bytes
    from internal_audits import services
    from internal_audits.models import Audit

    lead = User.objects.get(username="demo_supervisor")
    current = Audit.objects.get(pk=audit.pk)
    (stored,) = services.add_files(
        actor=lead,
        audit=current,
        expected_revision=current.revision,
        description=FILE_DESCRIPTION,
        files=[inspect_bytes(name, PDF)],
        reason="Keep the supporting evidence.",
    )
    return stored


def row_of(page: Page, heading: str, text: str):
    return page.locator(f"table[aria-labelledby={heading}] tbody tr", has_text=text)


def test_an_auditor_lists_what_was_examined_and_adds_files(
    page: Page, demo: Lab, view: View, tmp_path
):
    from internal_audits.models import AuditFile, ExaminedRecord
    from nonconformance.models import Nonconformance

    audit = audit_in_progress()
    before = ExaminedRecord.objects.filter(audit=audit, removed_at__isnull=True).count()
    ticket = readable_ticket()
    nc = Nonconformance.objects.order_by("pk").first()
    path = f"/audits/{audit.pk}/"

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(path)
    expect(page.locator("#examined-heading")).to_be_visible()

    def add(kind, number, note=""):
        page.get_by_role("link", name="Add what was examined", exact=True).click()
        dialog = dialog_of(page)
        dialog.get_by_label(kind, exact=True).check()
        field(dialog, "Number").fill(number)
        if note:
            field(dialog, "Note (optional)").fill(note)
        field(dialog, "Reason").fill("Support the audit conclusions.")
        dialog.get_by_role("button", name="Add", exact=True).click()
        expect(dialog).to_be_hidden()

    # A refused number keeps the dialog open with the message and what was typed; the right
    # number then saves from the same dialog.
    page.get_by_role("link", name="Add what was examined", exact=True).click()
    dialog = dialog_of(page)
    dialog.get_by_label("Ticket", exact=True).check()
    field(dialog, "Number").fill("REQ-999999")
    field(dialog, "Note (optional)").fill(NOTE)
    field(dialog, "Reason").fill("Support the audit conclusions.")
    dialog.get_by_role("button", name="Add", exact=True).click()
    expect(dialog).to_contain_text("No ticket you can open has that number.")
    expect(field(dialog, "Number")).to_have_value("REQ-999999")
    expect(dialog.get_by_label("Ticket", exact=True)).to_be_checked()
    field(dialog, "Number").fill(ticket.number)
    dialog.get_by_role("button", name="Add", exact=True).click()
    expect(dialog).to_be_hidden()

    row = row_of(page, "examined-heading", ticket.number)
    expect(row).to_have_count(1)
    expect(row).to_contain_text(NOTE)
    expect(row).to_contain_text("Ticket")

    add("Nonconformance or CAPA", nc.number.lower())
    expect(row_of(page, "examined-heading", nc.number)).to_have_count(1)

    add("Controlled document", DOCUMENT_NUMBER)
    document = row_of(page, "examined-heading", DOCUMENT_NUMBER)
    expect(document).to_contain_text("Version 2, in effect when examined")

    page.get_by_role("link", name="Add a record in another system", exact=True).click()
    dialog = dialog_of(page)
    pick(field(dialog, "System"), label="Example LIS")
    pick(field(dialog, "Record type"), label="Order")
    field(dialog, "Identifier").fill(RECORD_ID)
    field(dialog, "Label").fill(RECORD_LABEL)
    field(dialog, "Note (optional)").fill(NOTE)
    field(dialog, "Reason").fill("Cite the external evidence.")
    dialog.get_by_role("button", name="Add record", exact=True).click()
    expect(dialog).to_be_hidden()
    record = row_of(page, "examined-heading", RECORD_LABEL)
    expect(record).to_contain_text(RECORD_ID)
    expect(record).to_contain_text("in Example LIS")
    expect(page.locator("table[aria-labelledby=examined-heading] tbody tr")).to_have_count(
        before + 4
    )
    assert ExaminedRecord.objects.filter(audit=audit, removed_at__isnull=True).count() == before + 4

    # Files: a description is required; a refused save keeps the dialog.
    page.get_by_role("link", name="Add files", exact=True).click()
    dialog = dialog_of(page)
    chosen = {"name": FILE_NAME, "mimeType": "application/pdf", "buffer": PDF}
    dialog.locator("input[type=file]").set_input_files(chosen)
    field(dialog, "Reason").fill("Keep the supporting evidence.")
    dialog.get_by_role("button", name="Add files", exact=True).click()
    expect(dialog).to_contain_text("This field is required.")
    assert not AuditFile.objects.filter(audit=audit, original_name=FILE_NAME).exists()
    dialog.locator("input[type=file]").set_input_files(chosen)
    field(dialog, "Description").fill(FILE_DESCRIPTION)
    dialog.get_by_role("button", name="Add files", exact=True).click()
    expect(dialog).to_be_hidden()
    file_row = row_of(page, "files-heading", FILE_NAME)
    expect(file_row).to_have_count(1)
    expect(file_row).to_contain_text(FILE_DESCRIPTION)
    stored = AuditFile.objects.get(audit=audit, original_name=FILE_NAME)
    assert stored.added_by.username == "demo_supervisor"

    # The lead downloads it.
    with page.expect_download() as download:
        file_row.get_by_role("link", name=re.compile(f"^{FILE_NAME}")).click()
    assert download.value.suggested_filename
    assert page.url.endswith(path)

    for where in ("examined", "files"):
        page.locator(f"#{where}-heading").scroll_into_view_if_needed()
        no_sideways_scroll(page, f"{where} panel, {view.viewport['width']} px, {view.theme}")
    no_sideways_scroll(page, "audit page")
    assert page.console_errors == []


def test_removing_a_record_examined_keeps_it_with_the_reason(page: Page, demo: Lab):
    audit = audit_in_progress()
    ticket = readable_ticket()
    examine(audit, "ticket", number=ticket.number, note=NOTE)
    page.set_viewport_size(NARROW)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/audits/{audit.pk}/")
    row = row_of(page, "examined-heading", ticket.number)
    row.get_by_role("link", name=re.compile("^Remove")).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text(ticket.number)
    submit = dialog.get_by_role("button", name=re.compile("^Remove"))
    submit.click()
    expect(dialog).to_contain_text("required")
    no_sideways_scroll(page, "remove dialog")
    field(dialog, "Reason").fill("Synthetic: listed by mistake.")
    submit.click()
    expect(dialog).to_be_hidden()
    row = row_of(page, "examined-heading", ticket.number)
    expect(row).to_contain_text("Removed")
    expect(row).to_contain_text("Synthetic: listed by mistake.")
    expect(row.get_by_role("link", name=re.compile("^Remove"))).to_have_count(0)
    no_sideways_scroll(page, "audit page with a removed record")
    assert page.console_errors == []


def test_a_supervisor_withdraws_a_file_and_reads_who_downloaded(page: Page, demo: Lab):
    from internal_audits.models import AuditFileDownload

    audit = audit_in_progress()
    stored = add_file(audit)
    path = f"/audits/{audit.pk}/"
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(path)
    row = row_of(page, "files-heading", FILE_NAME)
    with page.expect_download():
        row.get_by_role("link", name=re.compile(f"^{FILE_NAME}")).click()
    assert AuditFileDownload.objects.filter(file=stored).count() == 1
    page.get_by_role("link", name="Who downloaded its files").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("Who downloaded")
    downloads = page.locator("table[aria-labelledby=downloads-heading] tbody tr")
    expect(downloads).to_have_count(1)
    expect(downloads).to_contain_text(FILE_NAME)
    expect(downloads).to_contain_text("demo_supervisor")
    no_sideways_scroll(page, "downloads")

    page.goto(path)
    row = row_of(page, "files-heading", FILE_NAME)
    row.get_by_role("link", name=re.compile("^Withdraw")).click()
    dialog = dialog_of(page)
    submit = dialog.get_by_role("button", name="Withdraw file", exact=True)
    submit.click()
    expect(dialog).to_contain_text("required")
    field(dialog, "Reason").fill("Synthetic: it named a patient.")
    submit.click()
    expect(dialog).to_be_hidden()
    row = row_of(page, "files-heading", FILE_NAME)
    expect(row).to_contain_text("Withdrawn")
    expect(row).to_contain_text("Synthetic: it named a patient.")
    expect(row.get_by_role("link", name=re.compile("^Withdraw"))).to_have_count(0)
    # A supervisor still has the download.
    expect(row.get_by_role("link", name=re.compile(f"^{FILE_NAME}"))).to_have_count(1)

    # Another staff reader sees the name, without a link.
    sign_in_fresh(page, "demo_client_services", demo)
    page.goto(path)
    row = row_of(page, "files-heading", FILE_NAME)
    expect(row).to_contain_text("Withdrawn")
    expect(row).to_contain_text("Synthetic: it named a patient.")
    expect(row.get_by_role("link")).to_have_count(0)
    expect(page.get_by_role("link", name="Who downloaded its files")).to_have_count(0)
    response = page.goto(f"/audits/{audit.pk}/files/{stored.pk}/")
    assert response.status == 403  # withdrawn: its bytes are for a supervisor
    response = page.goto(f"/audits/{audit.pk}/files/downloads/")
    assert response.status == 403
    page.wait_for_load_state("networkidle")


def test_the_add_form_works_by_keyboard(page: Page, demo: Lab):
    audit = audit_in_progress()
    ticket = readable_ticket()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/audits/{audit.pk}/")
    trigger = page.get_by_role("link", name="Add what was examined", exact=True)

    # Escape leaves the dialog and returns the focus to the link that opened it.
    trigger.focus()
    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    page.wait_for_load_state("networkidle")
    expect(dialog.get_by_label("Ticket", exact=True)).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()

    trigger.focus()
    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    page.wait_for_load_state("networkidle")
    ticket_kind = dialog.get_by_label("Ticket", exact=True)
    expect(ticket_kind).to_be_focused()  # the first control takes the focus
    page.keyboard.press("Space")
    expect(ticket_kind).to_be_checked()
    page.keyboard.press("Tab")
    number = field(dialog, "Number")
    # The radio group is left by Tab: either the number or a later radio comes next.
    while not number.evaluate("el => el === document.activeElement"):
        page.keyboard.press("Tab")
    page.keyboard.type(ticket.number)
    page.keyboard.press("Tab")
    expect(field(dialog, "Note (optional)")).to_be_focused()
    page.keyboard.type(NOTE)
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("combobox", name="Insert a saved reason")).to_be_focused()
    page.keyboard.press("Tab")
    expect(field(dialog, "Reason")).to_be_focused()
    page.keyboard.type("Support the audit conclusions.")
    page.keyboard.press("Tab")
    submit = dialog.get_by_role("button", name="Add", exact=True)
    while not submit.evaluate("el => el === document.activeElement"):
        page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    row = row_of(page, "examined-heading", ticket.number)
    expect(row).to_have_count(1)
    expect(row).to_contain_text(NOTE)
    # The focus is not lost to nowhere: it is on the page, not on the closed dialog.
    assert not page.evaluate("() => Boolean(document.activeElement.closest('#vr-form-dialog'))")
    assert page.console_errors == []


def test_a_reader_does_not_see_a_ticket_they_cannot_open(page: Page, demo: Lab):
    audit = audit_in_progress()
    open_ticket = readable_ticket()
    restricted = readable_ticket(restricted=True, hidden_from="demo_client_services")
    examine(audit, "ticket", number=open_ticket.number)
    examine(audit, "ticket", number=restricted.number)

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/audits/{audit.pk}/")
    expect(row_of(page, "examined-heading", restricted.number)).to_have_count(1)
    expect(row_of(page, "examined-heading", open_ticket.number)).to_have_count(1)

    sign_in_fresh(page, "demo_client_services", demo)
    page.goto(f"/audits/{audit.pk}/")
    expect(row_of(page, "examined-heading", open_ticket.number)).to_have_count(1)
    expect(page.locator("table[aria-labelledby=examined-heading]")).not_to_contain_text(
        restricted.number
    )
    expect(page.locator("main")).not_to_contain_text(restricted.number)
    expect(page.get_by_role("link", name="Add what was examined")).to_have_count(0)
    expect(page.get_by_role("link", name="Add files")).to_have_count(0)
    expect(page.get_by_role("link", name=re.compile("^Remove"))).to_have_count(0)


def test_signing_the_report_shows_what_was_examined_and_the_files(page: Page, demo: Lab):
    from accounts.models import User
    from internal_audits import services
    from internal_audits.models import Answer, Audit

    audit = audit_in_progress()
    lead = User.objects.get(username="demo_supervisor")
    for question in services.live_questions(audit).filter(answer=""):
        current = Audit.objects.get(pk=audit.pk)
        services.answer_question(
            actor=lead,
            audit=current,
            expected_revision=current.revision,
            question=question,
            answer=Answer.CONFORMING,
            reason="Record the outcome of the inspection.",
        )
    examine(audit, "ticket", number=readable_ticket().number)
    add_file(audit)
    audit.refresh_from_db()
    assert not services.report_refusal(audit)
    services.prepare_report(
        actor=lead,
        audit=audit,
        expected_revision=audit.revision,
        summary="Reviewed the evidence.",
        reason="The team has completed its review.",
    )

    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    sign_in(page, "demo_admin", demo.password)
    page.goto(f"/audits/{audit.pk}/")
    page.get_by_role("link", name="Sign report", exact=True).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("What you sign")
    expect(dialog).to_contain_text("What was examined")
    expect(dialog).to_contain_text("Files")
    no_sideways_scroll(page, "report signing dialog")
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
