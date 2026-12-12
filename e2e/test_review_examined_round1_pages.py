"""Browser checks for examined records, the audit's file history and their contextual help."""

import pytest
from conftest import NARROW
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_audit_examined import audit_in_progress
from test_review_audits_round1_browser import change, check_page, review_report

from accounts.models import User
from internal_audits import services
from internal_audits.models import Answer, Audit, AuditFile, AuditStatus, ExaminedRecord
from links.models import ExternalSystem

pytestmark = pytest.mark.django_db(transaction=True)


def test_examined_pages_help_and_record_navigation(page, view, demo):
    audit = audit_in_progress()
    lead = User.objects.get(username="demo_supervisor")
    file = AuditFile.objects.get(audit=audit)
    first_note = "Synthetic freezer inspection at receipt."
    second_note = "Synthetic freezer inspection after calibration."
    removal = "The first reference was for the receipt inspection."
    record = dict(
        system=ExternalSystem.objects.get(key="lis"),
        record_type="order",
        identifier="REVIEW-CAL-12345",
        identifier_scheme="Calibration log",
        display_label="Calibration record",
    )
    old = change(
        audit,
        services.link_examined_record,
        lead,
        note=first_note,
        **record,
        reason="Cite the external evidence.",
    )
    change(audit, services.remove_examined, lead, examined=old, reason=removal)
    row = change(
        audit,
        services.link_examined_record,
        lead,
        note=second_note,
        **record,
        reason="Cite the external evidence.",
    )
    for question in services.live_questions(audit).filter(answer=""):
        change(
            audit,
            services.answer_question,
            lead,
            question=question,
            answer=Answer.CONFORMING,
            reason="Record the outcome of the inspection.",
        )

    sign_in(page, lead.username, demo.password)
    for route, records, submit in (
        ("detail", (audit,), ""),
        ("examined-add", (audit,), "Add"),
        ("examined-record", (audit,), "Add record"),
        ("examined-remove", (audit, row), "Remove"),
        ("files-add", (audit,), "Add files"),
        ("file-withdraw", (audit, file), "Withdraw file"),
        ("report-prepare", (audit,), "Save report"),
    ):
        check_page(page, view, route, records, submit)

    page.goto(reverse("internal_audits:detail", args=[audit.pk]))
    examined = page.locator("table[aria-labelledby=examined-heading]")
    visible_record = examined.get_by_role("row").filter(has_text=second_note)
    visible_record.get_by_role("link", name=record["display_label"], exact=True).click()
    region = page.get_by_role("region", name="Internal audits", exact=False)
    historical, current = region.get_by_role("row").all()[1:]
    expect(historical).to_contain_text(first_note)
    expect(historical).to_contain_text(removal)
    expect(current).to_contain_text(second_note)
    expect(current).to_contain_text("Examined")
    assert page.evaluate("document.scrollingElement.scrollWidth") == view.viewport["width"]
    current.get_by_role("link", name=audit.number, exact=True).click()

    files = page.locator("table[aria-labelledby=files-heading]")
    with page.expect_download() as download:
        files.get_by_role("link", name=f"{file.original_name} (download)").click()
    assert download.value.suggested_filename == file.download_name
    check_page(page, view, "file-downloads", (audit,))
    expect(page.locator("table[aria-labelledby=downloads-heading]")).to_contain_text(
        file.original_name
    )
    page.get_by_role("link", name=f"Back to {audit.number}").click()
    assert page.url.endswith("#files-heading")
    expect(page.locator("#files-heading")).to_be_in_viewport()

    signer = review_report(audit, lead, demo, "report")
    page.context.clear_cookies()
    sign_in(page, signer.username, demo.password)
    check_page(page, view, "report", (audit,), "Sign report")
    reported = Audit.objects.get(status=AuditStatus.REPORTED)
    page.context.clear_cookies()
    sign_in(page, reported.manager.username, demo.password)
    check_page(page, view, "acknowledge", (reported,), "Acknowledge report")
    assert page.console_errors == []


@pytest.mark.browser_context_args(has_touch=True, is_mobile=True)
def test_examined_document_link_meets_the_phone_touch_target(page, demo):
    audit = audit_in_progress()
    document = ExaminedRecord.objects.get(audit=audit, kind="document").document
    page.set_viewport_size(NARROW)
    assert page.evaluate("matchMedia('(pointer: coarse)').matches")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("internal_audits:detail", args=[audit.pk]))
    link = page.locator("table[aria-labelledby=examined-heading]").get_by_role(
        "link", name=document.number, exact=True
    )
    link.scroll_into_view_if_needed()
    box = link.bounding_box()
    assert box["height"] >= 44 and box["width"] >= 44, (
        f"{document.number} link measures {box['width']:.1f} × {box['height']:.1f} px"
    )


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_full_page_upload_retries_only_the_selected_files(page, demo):
    audit = audit_in_progress()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("internal_audits:files-add", args=[audit.pk]))
    form = page.get_by_role("main")
    picker = form.locator("input[type=file]")
    good = {"name": "review-reading.txt", "mimeType": "text/plain", "buffer": b"4.2 C"}
    other = {"name": "review-empty.txt", "mimeType": "text/plain", "buffer": b""}
    picker.set_input_files([good, other])
    description = form.locator("[name=description]")
    description.fill("Synthetic minimum and maximum readings")
    field(form, "Reason").fill("Keep the supporting evidence.")
    submit = form.get_by_role("button", name="Add files", exact=True)
    submit.click()
    retry = form.locator("[data-vr-files-retry]")
    expect(retry).to_contain_text(good["name"])
    expect(retry).to_contain_text(other["name"])
    expect(description).to_have_value("Synthetic minimum and maximum readings")
    assert not AuditFile.objects.filter(audit=audit, original_name=good["name"]).exists()

    picker.set_input_files(good)
    retry.get_by_label("Leave out any listed files I do not choose again").check()
    submit.click()
    table = page.locator("table[aria-labelledby=files-heading]")
    expect(table).to_contain_text(good["name"])
    expect(table).not_to_contain_text(other["name"])
    assert AuditFile.objects.get(audit=audit, original_name=good["name"]).size == len(
        good["buffer"]
    )
