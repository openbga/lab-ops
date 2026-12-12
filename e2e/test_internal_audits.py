"""Internal audits in the browser, on the demonstration laboratory: a lead auditor plans an audit,
prepares its report, another supervisor signs and the manager acknowledges it. The lead closes
the finding through a nonconformance (desktop, light). The audit pages fit a phone in the dark
theme. Staff without the grant read an audit and a portal account is refused."""

import re
from datetime import timedelta

import pytest
from conftest import DESKTOP, NARROW, Lab
from django.utils import timezone
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

TITLE = "Synthetic audit of specimen storage"
FINDING_CLASS = "Minor nonconformity"
EXTRA_CLASS = "Synthetic class for the browser journey"


def sign_in_fresh(page: Page, username: str, demo: Lab):
    page.wait_for_load_state("networkidle")
    page.context.clear_cookies()
    sign_in(page, username, demo.password)


def dialog_of(page: Page):
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    return dialog


def saved(page: Page, dialog):
    """The dialog closes once the change is saved and the audit page shows it."""
    expect(dialog).to_be_hidden()


def person(username):
    from accounts.models import User

    user = User.objects.get(username=username)
    return user.get_full_name() or user.get_username()


def staff_label(username):
    return f"{person(username)} ({username})"


def audit_titled(title):
    from internal_audits.models import Audit

    return Audit.objects.get(title=title)


def no_sideways_scroll(page: Page, where: str):
    page.wait_for_load_state("networkidle")
    sizes = page.evaluate("() => [document.scrollingElement.scrollWidth, window.innerWidth]")
    assert sizes[0] <= sizes[1], f"{where}: page scrolls sideways ({sizes[0]} > {sizes[1]})"


def test_a_lead_auditor_runs_an_audit_from_plan_to_closed_finding(page: Page, demo: Lab):
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    today = timezone.localdate()

    sign_in(page, "demo_supervisor", demo.password)

    # A supervisor saves the finding classes first.
    page.goto("/audits/classes/")
    action = field(page, "Classes that need corrective action")
    action.fill(action.input_value().rstrip() + "\n" + EXTRA_CLASS)
    field(page, "Reason").fill("Apply the revised classification list.")
    page.get_by_role("button", name="Save classes", exact=True).click()
    expect(page.get_by_text("Finding classes saved.")).to_be_visible()

    # Plan the audit from the list.
    page.goto("/audits/")
    page.get_by_role("link", name="Plan an audit").first.click()
    field(page, "Title").fill(TITLE)
    field(page, "Areas audited").fill("Synthetic: specimen storage room")
    field(page, "Audit criteria").fill("Synthetic: the storage procedure.")
    field(page, "Planned from").fill((today + timedelta(days=3)).isoformat())
    field(page, "Planned to").fill((today + timedelta(days=4)).isoformat())
    pick(field(page, "Team responsible"), label="Accessioning")
    pick(field(page, "Manager"), label=staff_label("demo_technical"))
    pick(field(page, "Lead auditor"), label=person("demo_supervisor"))
    page.get_by_role("button", name="Plan audit", exact=True).click()
    expect(page.get_by_text("Audit planned.")).to_be_visible()
    expect(page.get_by_role("heading", level=1)).to_contain_text(TITLE)
    expect(page.get_by_text("Planned", exact=True).first).to_be_visible()
    audit = audit_titled(TITLE)
    audit_path = f"/audits/{audit.pk}/"
    expect(page).to_have_url(re.compile(re.escape(audit_path) + r"$"))

    # The checklist: several lines at once.
    page.get_by_role("link", name="Add questions", exact=True).first.click()
    dialog = dialog_of(page)
    field(dialog, "Questions").fill(
        "Synthetic: is the storage temperature logged?\n"
        "Synthetic: are specimens labelled in storage?\n"
        "Synthetic: is access to the room restricted?"
    )
    field(dialog, "Requirement or clause (optional)").fill("SYN-STORE-1")
    field(dialog, "Reason").fill("Cover the planned checks.")
    dialog.get_by_role("button", name="Add questions", exact=True).click()
    saved(page, dialog)
    checklist = page.locator("table[aria-labelledby=checklist-heading] tbody tr")
    expect(checklist).to_have_count(3)

    # Statement of independence, then start.
    page.get_by_role("link", name="Make statement").first.click()
    dialog = dialog_of(page)
    field(dialog, "Reason").fill("The work selected is outside my responsibilities.")
    dialog.get_by_role("button", name="Make statement", exact=True).click()
    saved(page, dialog)
    expect(page.get_by_role("link", name="Make statement")).to_have_count(0)
    page.get_by_role("link", name="Start audit", exact=True).click()
    dialog = dialog_of(page)
    field(dialog, "Reason").fill("The audit team is ready to begin.")
    dialog.get_by_role("button", name="Start audit", exact=True).click()
    saved(page, dialog)
    expect(page.get_by_text("In progress", exact=True).first).to_be_visible()

    # Answer: the first conforms, the second is a finding with a note, the third conforms.
    def answer(number, choice, note=""):
        checklist.nth(number - 1).get_by_role(
            "link", name=re.compile(rf"^(Answer|Change answer) question {number}$")
        ).click()
        dialog = dialog_of(page)
        dialog.get_by_label(choice, exact=True).check()
        if note:
            field(dialog, "Note").fill(note)
        field(dialog, "Reason").fill("Record the outcome of the inspection.")
        dialog.get_by_role("button", name="Save answer", exact=True).click()
        saved(page, dialog)

    answer(1, "Conforming")
    answer(2, "Finding", "Synthetic: the room has no temperature log for last week.")
    answer(3, "Conforming")
    expect(checklist.nth(1)).to_contain_text("no temperature log")

    # Record a finding from the question.
    checklist.nth(1).get_by_role("link", name=re.compile("^Record finding")).click()
    dialog = dialog_of(page)
    field(dialog, "What was found").fill("Synthetic: temperature not logged for a week.")
    pick(field(dialog, "Class"), label=FINDING_CLASS)
    field(dialog, "Requirement").fill("SYN-STORE-1: log the temperature each day.")
    field(dialog, "Evidence").fill("Synthetic: the log sheet is blank from Monday.")
    field(dialog, "Response due").fill((today + timedelta(days=30)).isoformat())
    field(dialog, "Reason").fill("Document the inspection evidence.")
    dialog.get_by_role("button", name="Record finding", exact=True).click()
    saved(page, dialog)
    finding = page.locator("#finding-1")
    expect(finding).to_contain_text(FINDING_CLASS)
    expect(finding).to_contain_text("needs corrective action")
    expect(finding).to_contain_text("Checklist question")

    # The lead prepares the report. A supervisor outside the audit signs it.
    page.get_by_role("link", name="Prepare report", exact=True).click()
    dialog = dialog_of(page)
    field(dialog, "Summary and conclusions").fill("Synthetic: one nonconformity found.")
    field(dialog, "Reason").fill("The team has completed its review.")
    dialog.get_by_role("button", name="Save report", exact=True).click()
    saved(page, dialog)
    expect(page.get_by_role("link", name="Sign report", exact=True)).to_have_count(0)
    sign_in_fresh(page, "demo_admin", demo)
    page.goto(audit_path)
    page.get_by_role("link", name="Sign report", exact=True).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("What you sign")
    expect(dialog).to_contain_text("Synthetic: one nonconformity found.")
    field(dialog, "Your username").fill("demo_admin")
    expect(dialog.get_by_role("group", name="Changes since the last signature")).to_be_visible()
    field(dialog, "Reason").fill("The findings support the report.")
    sign = dialog.get_by_role("button", name="Sign report", exact=True)
    field(dialog, "Your password").fill("not-the-password-" + demo.password[:4])
    sign.click()
    expect(dialog).to_contain_text("Incorrect password.")
    field(dialog, "Your username").fill("demo_admin")
    field(dialog, "Your password").fill(demo.password)
    sign.click()
    saved(page, dialog)
    expect(page.get_by_text("Reported", exact=True).first).to_be_visible()
    report = page.get_by_role("region", name="Report")
    expect(report).to_contain_text("Approved")
    expect(report).to_contain_text("Waiting for")
    expect(page.get_by_role("link", name="Record finding")).to_have_count(0)

    # The manager acknowledges it.
    sign_in_fresh(page, "demo_technical", demo)
    page.goto(audit_path)
    page.get_by_role("link", name="Acknowledge report", exact=True).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("What you sign")
    field(dialog, "Your username").fill("demo_technical")
    field(dialog, "Your password").fill(demo.password)
    field(dialog, "Reason").fill("I have reviewed the approved report.")
    dialog.get_by_role("button", name="Acknowledge report", exact=True).click()
    saved(page, dialog)
    expect(page.get_by_role("region", name="Report")).to_contain_text("Acknowledged")
    expect(page.get_by_role("link", name="Close finding")).to_have_count(0)

    # The lead opens a nonconformance for the finding, then closes it.
    sign_in_fresh(page, "demo_supervisor", demo)
    page.goto(audit_path)
    expect(page.get_by_role("button", name="Close finding")).to_be_disabled()
    page.get_by_role("link", name=re.compile("^Raise a nonconformance")).click()
    dialog = dialog_of(page)
    expect(field(dialog, "Title")).to_have_value(re.compile(r"^.+-F1: Synthetic: temperature"))
    expect(field(dialog, "What happened")).to_have_value(re.compile("Synthetic: temperature"))
    pick(field(dialog, "Severity"), label="Minor")
    field(dialog, "Reason").fill("Investigate the finding.")
    dialog.get_by_role("button", name="Raise nonconformance", exact=True).click()
    expect(page).to_have_url(re.compile(r"/quality/nonconformances/\d+/$"))
    expect(page.get_by_role("main")).to_contain_text("Synthetic: temperature")
    page.goto(audit_path)
    expect(page.locator("#finding-1")).to_contain_text("opened from this finding")
    page.get_by_role("link", name=re.compile("^Close finding")).click()
    dialog = dialog_of(page)
    field(dialog, "What was carried out and how it was checked").fill(
        "Synthetic: log restarted; checked the next two weeks."
    )
    field(dialog, "Reason").fill("The correction has been checked.")
    dialog.get_by_role("button", name="Close finding", exact=True).click()
    saved(page, dialog)
    expect(page.locator("#finding-1")).to_contain_text("Closed")
    expect(page.get_by_text("Closed", exact=True).first).to_be_visible()
    expect(page.get_by_text("This audit is closed")).to_be_visible()
    page.get_by_role("link", name="Record history", exact=True).click()
    expect(page.get_by_role("main")).to_contain_text("The correction has been checked.")
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_the_audit_pages_fit_a_phone_in_the_dark(page: Page, demo: Lab):
    from accounts.models import User
    from internal_audits import services
    from internal_audits.models import Answer, Audit, AuditStatus

    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    for question in services.live_questions(audit).filter(answer=""):
        services.answer_question(
            actor=lead,
            audit=Audit.objects.get(pk=audit.pk),
            expected_revision=Audit.objects.get(pk=audit.pk).revision,
            question=question,
            answer=Answer.CONFORMING,
            reason="Record the outcome of the inspection.",
        )
    assert not services.report_refusal(Audit.objects.get(pk=audit.pk))

    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/audits/")
    expect(page.get_by_role("link", name="Plan an audit").first).to_be_visible()
    expect(page.get_by_role("link", name=audit.number)).to_be_visible()
    expect(
        page.get_by_role("search").or_(page.get_by_role("button", name=re.compile("Filter"))).first
    ).to_be_visible()
    no_sideways_scroll(page, "Audits list")

    page.goto("/audits/findings/")
    expect(page.get_by_role("heading", level=1)).to_contain_text("Audit findings")
    expect(
        page.get_by_role("search").or_(page.get_by_role("button", name=re.compile("Filter"))).first
    ).to_be_visible()
    no_sideways_scroll(page, "Audit findings list")

    page.goto(f"/audits/{audit.pk}/")
    expect(page.get_by_role("heading", level=1)).to_contain_text(audit.title)
    sign_link = page.get_by_role("link", name="Prepare report", exact=True)
    expect(sign_link).to_be_visible()
    sign_link.scroll_into_view_if_needed()
    no_sideways_scroll(page, "Audit page")
    checklist = page.locator("table[aria-labelledby=checklist-heading]")
    checklist.scroll_into_view_if_needed()
    expect(checklist.get_by_role("link", name=re.compile("^Change answer")).first).to_be_visible()
    no_sideways_scroll(page, "Checklist")
    finding = page.locator("#finding-1")
    finding.scroll_into_view_if_needed()
    expect(finding).to_be_visible()
    no_sideways_scroll(page, "Finding section")

    sign_link.click()
    dialog = dialog_of(page)
    no_sideways_scroll(page, "Report preparation")
    field(dialog, "Summary and conclusions").fill("Synthetic inspection complete.")
    field(dialog, "Reason").fill("The team has completed its review.")
    dialog.get_by_role("button", name="Save report", exact=True).click()
    saved(page, dialog)
    sign_in_fresh(page, "demo_admin", demo)
    page.goto(f"/audits/{audit.pk}/")
    page.get_by_role("link", name="Sign report", exact=True).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("What you sign")
    sign = dialog.get_by_role("button", name="Sign report", exact=True)
    sign.scroll_into_view_if_needed()
    expect(sign).to_be_visible()
    box = sign.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= NARROW["width"]
    no_sideways_scroll(page, "Report signing page")
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_staff_without_the_grant_read_an_audit_and_a_portal_account_is_refused(
    page: Page, demo: Lab
):
    from internal_audits.models import Audit, AuditStatus

    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/audits/{audit.pk}/")
    expect(page.get_by_role("heading", level=1)).to_contain_text(audit.title)
    expect(page.get_by_text("Read only", exact=True)).to_be_visible()
    for name in ("Edit plan", "Add questions", "Record finding", "Start audit", "Sign report"):
        expect(page.get_by_role("link", name=re.compile(f"^{name}"))).to_have_count(0)
    expect(page.get_by_role("link", name=re.compile("^Answer"))).to_have_count(0)
    page.goto("/audits/")
    expect(page.get_by_role("link", name="Plan an audit")).to_have_count(0)

    sign_in_fresh(page, "demo_client", demo)
    response = page.goto("/audits/")
    assert response.status == 403
    response = page.goto(f"/audits/{audit.pk}/")
    assert response.status == 403
    page.wait_for_load_state("networkidle")
