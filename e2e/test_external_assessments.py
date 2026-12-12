"""Record and follow up a synthetic external visit at desktop and phone widths."""

import re
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Locator, Page, expect

from core.lookups import staff_label
from core.models import Lab, LabModule

pytestmark = pytest.mark.django_db(transaction=True)

BODY = "Example Assessment Board"
CORRECTED_BODY = "Example Laboratory Assessment Board"
REFERENCE = "SYN-EA-04"
FINDING = "The synthetic dispatch desk did not record its weekly stock check."
PLAN = "Assign a second reviewer and check the next four weeks of records."
CORRECTION = "Use the name printed on the assessor's letter."
REMOVAL = "The reference links to a duplicate quality record."
DESKTOP = {"width": 1280, "height": 860}


def open_form(trigger: Locator, name: str) -> Locator:
    trigger.press("Enter")
    dialog = trigger.page.get_by_role("dialog", name=name, exact=True)
    expect(dialog).to_be_visible()
    return dialog


def submit(dialog: Locator, name: str) -> None:
    dialog.get_by_role("button", name=name, exact=True).press("Enter")
    expect(dialog).to_be_hidden()


def assert_fits(page: Page) -> None:
    width = page.viewport_size["width"]
    scroll_width = page.evaluate("document.documentElement.scrollWidth")
    assert scroll_width <= width, f"Page is {scroll_width}px wide at a {width}px viewport"


def check_layout(surface: Locator, phone: dict, theme: str, label: str, screenshots: str | None):
    page = surface.page
    original = page.viewport_size
    for size in (DESKTOP, phone):
        page.set_viewport_size(size)
        expect(surface).to_be_visible()
        expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
        assert_fits(page)
        if screenshots:
            scroll_top = page.evaluate("window.scrollY")
            page.evaluate("window.scrollTo(0, 0)")
            filename = f"assessment-{label}-{size['width']}-{theme}.png"
            page.screenshot(path=Path(screenshots) / filename, full_page=True)
            page.evaluate("y => window.scrollTo(0, y)", scroll_top)
    page.set_viewport_size(original)


@pytest.mark.parametrize(
    ("theme", "phone", "action"),
    [
        pytest.param("light", {"width": 430, "height": 900}, "Raise nonconformance", id="light"),
        pytest.param("dark", {"width": 360, "height": 780}, "Start CAPA", id="dark"),
    ],
)
def test_record_correct_and_follow_up_an_external_assessment(
    page: Page, request, theme: str, phone: dict, action: str
):
    from internal_audits.models import ExternalAssessment

    mobile_journey = theme == "dark"
    page.set_viewport_size(phone if mobile_journey else DESKTOP)
    page.emulate_media(color_scheme=theme)
    screenshots = request.config.getoption("--screenshots-dir")
    today = timezone.localdate()
    visited_on = (today - timedelta(days=12)).isoformat()
    due_on = (today + timedelta(days=7)).isoformat()
    password = secrets.token_urlsafe(24)
    Lab.objects.create(name="Example Laboratory")
    LabModule.objects.bulk_create(
        [LabModule(key=key, is_enabled=True) for key in ("internal_audits", "nonconformance")]
    )
    supervisor = make_user("assessment-supervisor", password, "supervisor")
    owner = make_user("assessment-owner", password, "technical")
    owner.last_name = "Dispatch Reviewer"
    owner.save(update_fields=["last_name"])

    sign_in(page, supervisor.username, password)
    main = page.get_by_role("main")
    page.goto(reverse("internal_audits:list"))
    main.get_by_role("link", name="External assessments", exact=True).press("Enter")
    register = reverse("internal_audits:assessment-list")
    expect(page).to_have_url(register)

    new = main.get_by_role("link", name="New external assessment", exact=True).first
    dialog = open_form(new, "New external assessment")
    help_button = dialog.locator("[data-vr-documentation-toggle]")
    help_button.press("Enter")
    help_panel = page.locator("#vr-documentation")
    help_title = help_panel.get_by_role("heading", level=2)
    expect(help_title).to_have_text("New external assessment")
    expect(help_panel.locator("[data-vr-documentation-id]")).to_have_attribute(
        "data-vr-documentation-id", "internal-audits-assessment-create"
    )
    help_title.press("Escape")
    expect(help_panel).to_be_hidden()
    expect(help_button).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(new).to_be_focused()
    dialog = open_form(new, "New external assessment")
    pick(field(dialog, "Type"), label="Inspection")
    field(dialog, "Assessing body").fill(BODY)
    field(dialog, "Visit date").fill(visited_on)
    check_layout(dialog, phone, theme, "form", screenshots)
    submit(dialog, "Create assessment")

    assessment = ExternalAssessment.objects.get(body=BODY)
    detail_url = reverse("internal_audits:assessment-detail", args=[assessment.pk])
    expect(page).to_have_url(detail_url)
    edit = main.get_by_role("link", name="Edit external assessment", exact=True)
    dialog = open_form(edit, "Edit external assessment")
    field(dialog, "Assessing body").fill(CORRECTED_BODY)
    # Use server validation so focus and the entered correction are checked across a form refresh.
    dialog.locator("form").evaluate("form => form.noValidate = true")
    dialog.get_by_role("button", name="Save changes", exact=True).press("Enter")
    reason = field(dialog, "Reason")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(field(dialog, "Assessing body")).to_have_value(CORRECTED_BODY)
    reason.fill(CORRECTION)
    submit(dialog, "Save changes")
    expect(main).to_contain_text(CORRECTED_BODY)
    expect(main.get_by_role("region", name="History")).to_contain_text(CORRECTION)

    page.goto(register)
    if mobile_journey:
        filters = main.get_by_role("button", name="Filter and sort")
        filters.press("Enter")
        sheet = page.get_by_role("dialog", name="Filter and sort")
        expect(sheet).to_be_focused()
        expect(sheet.get_by_role("heading", name="Sort by")).to_be_visible()
        assert_fits(page)
        page.keyboard.press("Escape")
        expect(sheet).to_be_hidden()
        expect(filters).to_be_focused()
        filters.press("Enter")
        expect(sheet).to_be_focused()
    search = page.get_by_role("search", name="Filter external assessments")
    search.get_by_role("searchbox").fill(CORRECTED_BODY)
    search.get_by_role("button", name="Apply", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(r"[?&]q=Example\+Laboratory\+Assessment\+Board"))
    row = main.get_by_role("row").filter(has_text=CORRECTED_BODY)
    expect(row).to_contain_text(visited_on)
    check_layout(row, phone, theme, "register", screenshots)
    row.get_by_role("link", name=assessment.number, exact=True).press("Enter")
    expect(page).to_have_url(detail_url)

    add = main.get_by_role("link", name="Add finding", exact=True)
    dialog = open_form(add, "Add finding")
    field(dialog, "Reference").fill(REFERENCE)
    field(dialog, "Finding").fill(FINDING)
    field(dialog, "Due date").fill(due_on)
    pick(field(dialog, "Owner"), label=staff_label(owner))
    field(dialog, "Response plan").fill(PLAN)
    field(dialog, "Reason").fill("Record the finding from the visit letter.")
    submit(dialog, "Add finding")
    finding = assessment.findings.get(reference=REFERENCE)
    finding_url = f"{detail_url}#finding-{finding.pk}"
    heading = page.locator(f"#finding-{finding.pk}")
    expect(heading).to_contain_text(REFERENCE)
    findings = main.get_by_role("region", name="Findings", exact=True)
    record = findings.locator(".vr-panel-body").filter(has=heading)
    expect(record.get_by_text(owner.get_full_name(), exact=True)).to_be_visible()
    expect(record.get_by_text(due_on, exact=True)).to_be_visible()
    expect(record.get_by_text(PLAN, exact=True)).to_be_visible()

    dialog = open_form(record.get_by_role("link", name=action, exact=True), action)
    title = "Review the synthetic dispatch stock checks"
    title_field = field(dialog, "Title")
    expect(title_field).to_have_value(f"Finding {finding.number}")
    title_field.fill(title)
    if action == "Raise nonconformance":
        statement = field(dialog, "What happened")
        pick(field(dialog, "Severity"), label="Minor")
    else:
        statement = field(dialog, "Problem statement")
    expect(statement).to_be_empty()
    statement.fill("Synthetic dispatch stock checks need a named reviewer.")
    field(dialog, "Reason").fill("Follow up the assessor's finding in the quality workflow.")
    submit(dialog, action)
    expect(main.get_by_role("heading", level=1)).to_contain_text(title)
    target_url = page.url
    backlinks = main.get_by_role("region", name="External findings")
    backlink = backlinks.get_by_role("link", name=finding.number, exact=True)
    expect(backlink).to_have_attribute("href", finding_url)
    check_layout(backlinks, phone, theme, "backlink", screenshots)
    backlink.press("Enter")
    expect(page).to_have_url(finding_url)
    target_link = record.locator(f'a[href="{urlsplit(target_url).path}"]')
    expect(target_link).to_be_visible()
    check_layout(record, phone, theme, "finding", screenshots)

    if mobile_journey:
        withdraw = record.get_by_role("link", name="Withdraw finding", exact=True)
        dialog = open_form(withdraw, "Withdraw finding")
        field(dialog, "Reason").fill("The assessor withdrew this item in the amended letter.")
        submit(dialog, "Withdraw finding")
        expect(record.locator("dd").get_by_text("Withdrawn", exact=True)).to_be_visible()
        expect(target_link).to_be_visible()
    else:
        complete = record.get_by_role("link", name="Complete finding", exact=True)
        dialog = open_form(complete, "Complete finding")
        field(dialog, "Completion note").fill("The reviewer checked four weeks of records.")
        field(dialog, "Reason").fill("The response has been carried out and checked.")
        submit(dialog, "Complete finding")
        expect(record.locator("dd").get_by_text("Completed", exact=True)).to_be_visible()
        expect(target_link).to_be_visible()
        remove = record.get_by_role("link", name=re.compile(r"^Remove link to "))
        dialog = open_form(remove, "Remove link")
        field(dialog, "Reason").fill(REMOVAL)
        submit(dialog, "Remove link")
        expect(record).to_contain_text(REMOVAL)
        page.goto(target_url)
        expect(main.get_by_role("heading", level=1)).to_contain_text(title)
        expect(main.locator(f'a[href="{finding_url}"]')).to_have_count(0)

    assert_fits(page)
    assert page.console_errors == []
