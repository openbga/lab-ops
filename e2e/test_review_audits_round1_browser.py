"""Internal audit forms, their operator help, and what the signer can read in Chromium."""

import re

import pytest
from django.urls import reverse
from helpers import field, make_user, native_select, sign_in
from playwright.sync_api import expect

from accounts.models import User
from internal_audits import services
from internal_audits.forms import RECORDED_ACTION, recorded_label
from internal_audits.models import Answer, Audit, AuditStatus, FindingLink

pytestmark = pytest.mark.django_db(transaction=True)


def audit_url(route, *records):
    return reverse(f"internal_audits:{route}", args=[record.pk for record in records])


def change(audit, service, actor, **fields):
    audit.refresh_from_db()
    return service(actor=actor, audit=audit, expected_revision=audit.revision, **fields)


def independent_supervisor(demo):
    """A reviewer outside the demonstration audits, including the one managed by admin."""
    return make_user("synthetic_reviewer", demo.password, "supervisor")


def review_report(audit, lead, demo, route):
    change(
        audit,
        services.prepare_report,
        lead,
        summary="Synthetic equipment records checked.",
        reason="The team has completed its review.",
    )
    signer = independent_supervisor(demo)
    if route == "acknowledge":
        change(audit, services.sign_report, signer, reason="The findings support the report.")
        return audit.manager
    return signer


def show_help(page, route):
    dialog = page.locator("#vr-form-dialog")
    toolbar = dialog if dialog.is_visible() else page.locator(".vr-topbar")
    toolbar.locator("[data-vr-documentation-toggle]").click()
    panel = page.locator("#vr-documentation")
    article = panel.locator("[data-vr-documentation-id]")
    expect(article).to_have_attribute("data-vr-documentation-id", f"internal-audits-{route}")
    return panel


def check_page(page, view, route, records=(), submit=""):
    address = audit_url(route, *records)
    response = page.goto(address)
    assert response.status == 200, address
    assert "no-store" in response.headers["cache-control"], address
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    if submit:
        dialog = page.locator("#vr-form-dialog")
        expect(dialog).to_be_visible()
        button = dialog.get_by_role("button", name=submit, exact=True)
        expect(button).to_be_enabled()
        button.scroll_into_view_if_needed()
        bounds = button.bounding_box()
        assert 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= view.viewport["width"] + 1
    width = page.evaluate("document.scrollingElement.scrollWidth")
    assert width <= view.viewport["width"], f"{address}: content is {width}px wide"
    help_panel = show_help(page, route)
    help_panel.get_by_role("button", name="Close documentation").click()
    expect(help_panel).to_be_hidden()


def test_all_audit_routes_fit_and_open_their_own_help(page, demo, view):
    planned = Audit.objects.get(status=AuditStatus.PLANNED)
    running = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    reported = Audit.objects.get(status=AuditStatus.REPORTED)
    closed = Audit.objects.get(status=AuditStatus.CLOSED)
    lead = User.objects.get(username="demo_supervisor")
    sign_in(page, lead.username, demo.password)
    for route in ("list", "finding-list", "classes"):
        check_page(page, view, route)
    for audit in (planned, running, reported, closed):
        check_page(page, view, "detail", (audit,))
        expect(page.get_by_role("heading", level=1)).to_contain_text(audit.number)
        expect(page.get_by_role("main")).to_contain_text(audit.get_status_display())

    planned_q = services.live_questions(planned).first()
    running_q = services.live_questions(running).first()
    running_finding = services.live_findings(running).get()
    answer_link = FindingLink.objects.get(finding__audit=reported)
    reported_finding = answer_link.finding
    forms = (
        ("create", (), "Plan audit"),
        ("plan", (planned,), "Save plan"),
        ("statement", (planned,), "Make statement"),
        ("start", (planned,), "Start audit"),
        ("questions-add", (planned,), "Add questions"),
        ("question-edit", (planned, planned_q), "Save question"),
        ("question-remove", (planned, planned_q), "Remove question"),
        ("question-answer", (running, running_q), "Save answer"),
        ("finding-add", (running,), "Record finding"),
        ("finding-edit", (running, running_finding), "Save finding"),
        ("finding-withdraw", (running, running_finding), "Withdraw finding"),
        ("finding-link", (running, running_finding), "Link record"),
        ("finding-nc", (running, running_finding), "Raise nonconformance"),
        ("finding-capa", (running, running_finding), "Start CAPA"),
        ("manager", (reported,), "Name manager"),
        ("finding-close", (reported, reported_finding), "Close finding"),
        ("finding-unlink", (reported, reported_finding, answer_link), "Remove record"),
    )
    for route, records, button in forms:
        check_page(page, view, route, records, button)

    for question in services.live_questions(running).filter(answer=""):
        change(
            running,
            services.answer_question,
            lead,
            question=question,
            answer=Answer.CONFORMING,
            reason="Record the outcome of the inspection.",
        )
    check_page(page, view, "report-prepare", (running,), "Save report")
    signer = review_report(running, lead, demo, "report")
    page.context.clear_cookies()
    sign_in(page, signer.username, demo.password)
    check_page(page, view, "report", (running,), "Sign report")

    for link in (answer_link, FindingLink.objects.get(finding__audit=closed)):
        if link.capa_id:
            address = reverse("nonconformance:capa-detail", args=[link.capa_id])
        else:
            address = reverse("nonconformance:detail", args=[link.nonconformance_id])
        page.goto(address)
        region = page.get_by_role("region", name=re.compile("^Audit findings"))
        record = link.finding
        code = f"{record.audit.number}-F{record.number}"
        region.get_by_role("link", name=code, exact=True).click()
        expect(page).to_have_url(
            re.compile(rf"/audits/{record.audit_id}/#finding-{record.number}$")
        )
        expect(page.locator(f"#finding-{record.number}")).to_contain_text(record.statement)

    page.context.clear_cookies()
    sign_in(page, reported.manager.username, demo.password)
    check_page(page, view, "acknowledge", (reported,), "Acknowledge report")
    assert page.console_errors == []


def test_finding_editor_labels_the_class_with_the_rule_that_will_apply(page, demo):
    lead = User.objects.get(username="demo_supervisor")
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    finding = services.live_findings(audit).get()
    assert finding.needs_action
    settings = services.current_settings()
    services.save_settings(
        actor=lead,
        expected_revision=settings.revision,
        action_classes="",
        other_classes=finding.finding_class,
        reason="Apply the revised classification list.",
    )
    sign_in(page, lead.username, demo.password)
    page.goto(audit_url("finding-edit", audit, finding))
    dialog = page.locator("#vr-form-dialog")
    select = native_select(field(dialog, "Class"))
    # Adopted: each value names the list it was chosen from (services.class_choice), and the
    # finding's own class, now on the other list, is offered first in a group of its own naming
    # the rule it keeps (forms.RECORDED_ACTION).
    expect(select).to_have_value(services.class_choice(finding.finding_class, True))
    field(dialog, "Class").click()
    options = dialog.get_by_role(
        "option", name=recorded_label(finding.finding_class, True), exact=True
    )
    expect(options.first).to_be_visible()
    group = options.first.evaluate(
        "el => el.closest('.optgroup')?.querySelector('.optgroup-header')?.innerText"
    )
    assert group == RECORDED_ACTION, f"{finding.finding_class}: {group}"


@pytest.mark.parametrize("route", ("report", "acknowledge"))
def test_signed_answer_names_its_author_in_the_preview(page, demo, route):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    other = User.objects.get(username="demo_admin")
    plan = {
        key: getattr(audit, key)
        for key in (
            "title",
            "areas",
            "processes",
            "requirements",
            "criteria",
            "planned_from",
            "planned_to",
            "team",
            "manager",
        )
    }
    change(
        audit,
        services.update_plan,
        lead,
        **plan,
        lead=lead,
        auditors=[other],
        reason="Another auditor will check the remaining equipment records.",
    )
    change(audit, services.state_independence, other, reason="Checked independent records.")
    for question in services.live_questions(audit).filter(answer=""):
        change(
            audit,
            services.answer_question,
            other,
            question=question,
            answer=Answer.CONFORMING,
            reason="Record the outcome of the inspection.",
        )
    change(
        audit,
        services.update_plan,
        lead,
        **plan,
        lead=lead,
        auditors=[],
        reason="The second auditor finished the assigned checks.",
    )
    audit.refresh_from_db()
    facts = services.report_facts(audit)
    answer = next(q for q in facts["questions"] if q["by"]["id"] == other.pk)
    signer = review_report(audit, lead, demo, route)
    sign_in(page, signer.username, demo.password)
    page.goto(audit_url(route, audit))
    preview = page.get_by_role("group", name="What you sign")
    expect(preview).to_contain_text(answer["text"])
    assert answer["by"]["name"] in preview.inner_text(), (
        f"The signed answer to question {answer['number']} names {answer['by']['name']}, "
        "but the preview omits this person."
    )


def test_start_help_describes_signing_an_audit_without_questions(page, demo):
    lead = User.objects.get(username="demo_supervisor")
    audit = Audit.objects.get(status=AuditStatus.PLANNED)
    for question in services.live_questions(audit):
        change(
            audit,
            services.remove_question,
            lead,
            question=question,
            reason="Outside the revised scope.",
        )
    sign_in(page, lead.username, demo.password)
    page.goto(audit_url("start", audit))
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    help_text = show_help(page, "start").inner_text()
    page.locator("#vr-documentation").get_by_role("button", name="Close documentation").click()
    field(dialog, "Reason").fill("The audit team is ready to begin.")
    dialog.get_by_role("button", name="Start audit", exact=True).click()
    expect(dialog).to_be_hidden()

    change(audit, services.state_independence, lead, reason="Checked another person's records.")
    signer = review_report(audit, lead, demo, "report")
    page.context.clear_cookies()
    sign_in(page, signer.username, demo.password)
    page.goto(audit_url("report", audit))
    expect(dialog.get_by_role("group", name="What you sign")).to_contain_text("No questions.")
    expect(dialog.get_by_role("button", name="Sign report", exact=True)).to_be_enabled()
    assert "the report needs both later" not in help_text, (
        "Start audit help says the report needs both statements and questions, "
        "but Sign report is available with no questions."
    )


def test_finding_columns_can_be_changed_and_remembered(page, demo):
    sign_in(page, "demo_client_services", demo.password)
    page.goto(audit_url("finding-list"))
    table = page.get_by_role("table", name="Audit findings")
    expect(table.get_by_role("row").nth(1)).to_be_visible()
    chooser = page.get_by_role("button", name="Columns", exact=True)
    expect(chooser).to_be_visible()
    chooser.click()
    dialog = page.get_by_role("dialog", name="Columns")
    dialog.get_by_role("checkbox", name="Class", exact=True).uncheck()
    page.keyboard.press("Escape")
    page.wait_for_load_state("networkidle")
    page.reload()
    expect(table.get_by_role("columnheader", name=re.compile("^Class"))).to_have_count(0)
    expect(table.get_by_role("columnheader", name=re.compile("^Finding"))).to_be_visible()


def test_audit_hides_remove_record_when_nonconformance_is_off(page, demo):
    from core.models import LabModule
    from core.modules import set_enabled

    audit = Audit.objects.get(status=AuditStatus.REPORTED)
    link = FindingLink.objects.get(finding__audit=audit)
    set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key=services.NC_MODULE,
        enabled=False,
        expected_revision=LabModule.objects.get(key=services.NC_MODULE).revision,
        reason="Synthetic module switch for this test.",
    )
    sign_in(page, audit.manager.username, demo.password)
    page.goto(audit_url("detail", audit))
    finding = page.locator(f"#finding-{link.finding.number}")
    expect(finding).to_contain_text("The nonconformance module is not in use")
    assert finding.get_by_role("link", name=f"Remove {link.capa.number}").count() == 0, (
        f"Remove {link.capa.number} is still offered with the nonconformance module off."
    )
