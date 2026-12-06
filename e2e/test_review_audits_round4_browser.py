"""Confirm the as-recorded class labels and the revised operator help in Chromium."""

from datetime import UTC

import pytest
from helpers import field, native_select, sign_in
from playwright.sync_api import expect
from test_internal_audits import sign_in_fresh
from test_review_audits_round1_browser import audit_url, change, show_help
from test_review_audits_round2_browser import add_observation, finish_checklist
from test_review_audits_round3_browser import set_classes

from accounts.models import User
from core import modules
from core.models import LabModule
from internal_audits import services
from internal_audits.models import Audit, AuditStatus, FindingLink

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def findings_with_opposite_rules(demo):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    action = services.live_findings(audit).get()
    other = add_observation(audit, lead, "The shift log has an additional signed copy.")
    assert action.needs_action and not other.needs_action
    return (
        audit,
        lead,
        [
            (action, "needs corrective action"),
            (other, "needs no corrective action"),
        ],
    )


def test_moved_classes_name_their_recorded_rules_in_the_keyboard_menu(
    page, demo, findings_with_opposite_rules, view
):
    audit, lead, findings = findings_with_opposite_rules
    action, other = (finding for finding, _ in findings)
    set_classes(lead, [other.finding_class], [action.finding_class])
    sign_in(page, lead.username, demo.password)
    for finding, rule in findings:
        original_name = finding.finding_class
        original_rule = finding.needs_action
        page.goto(audit_url("finding-edit", audit, finding))
        dialog = page.locator("#vr-form-dialog")
        expect(dialog).to_be_visible()
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        control = field(dialog, "Class")
        submitted = native_select(control)
        control.focus()
        control.press("Enter")
        recorded_name = f"{original_name} (as recorded: {rule})"
        recorded = dialog.get_by_role("option", name=recorded_name, exact=True)
        expect(recorded).to_be_visible()
        expect(dialog.get_by_role("option", name=original_name, exact=True)).to_be_visible()
        assert page.evaluate("document.scrollingElement.scrollWidth") <= view.viewport["width"]
        recorded.click()
        expect(submitted).to_have_value(services.class_choice(original_name, original_rule))
        evidence = f"Retained evidence for finding {finding.number}."
        field(dialog, "Evidence").fill(evidence)
        dialog.get_by_role("button", name="Save finding", exact=True).click()
        expect(dialog).to_be_hidden()
        finding.refresh_from_db()
        assert (finding.finding_class, finding.needs_action, finding.evidence) == (
            original_name,
            original_rule,
            evidence,
        )


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_removed_classes_keep_their_qualified_names_in_the_native_select(
    page, demo, findings_with_opposite_rules
):
    audit, lead, findings = findings_with_opposite_rules
    set_classes(lead, ["Verification required"], ["Improvement"])
    sign_in(page, lead.username, demo.password)
    for finding, rule in findings:
        page.goto(audit_url("finding-edit", audit, finding))
        native = page.get_by_role("combobox", name="Class")
        expected = f"{finding.finding_class} (as recorded: {rule})"
        recorded = native.get_by_role("option", name=expected, exact=True)
        expect(recorded).to_have_count(1)
        expect(native.locator("option:checked")).to_have_text(expected)
        expect(native.get_by_role("option", name=finding.finding_class, exact=True)).to_have_count(
            0
        )
        expect(native).to_have_value(
            services.class_choice(finding.finding_class, finding.needs_action)
        )


@pytest.mark.parametrize("route", ["report", "acknowledge"])
def test_signing_help_names_started_beside_the_other_displayed_plan_facts(page, demo, route):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    finish_checklist(audit, lead)
    if route == "acknowledge":
        change(audit, services.sign_report, lead, summary="The scheduled checks were completed.")
    signer = audit.manager if route == "acknowledge" else lead
    sign_in(page, signer.username, demo.password)
    page.goto(audit_url(route, audit))
    preview = page.get_by_role("group", name="What you sign")
    expect(preview).to_be_visible()
    help_panel = show_help(page, route)
    help_panel.locator("summary").get_by_text("What you sign", exact=True).click()
    item = help_panel.get_by_text("Audit, Planned, Started, Team responsible, Manager", exact=True)
    expect(item).to_be_visible()
    expect(item.locator("xpath=following-sibling::dd[1]")).to_contain_text("when it was started")
    help_panel.get_by_role("button", name="Close documentation").click()
    for name, expected in (
        ("Audit", audit.number),
        ("Audit", audit.title),
        ("Planned", audit.planned_from.isoformat()),
        ("Planned", audit.planned_to.isoformat()),
        ("Started", audit.started_at.astimezone(UTC).isoformat(timespec="seconds")),
        ("Team responsible", audit.team.name),
        ("Manager", audit.manager.get_full_name()),
    ):
        value = preview.get_by_text(name, exact=True).locator("xpath=following-sibling::dd[1]")
        expect(value).to_contain_text(expected)


def test_named_manager_removes_withdrawn_link_after_the_module_is_restored(page, demo):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    admin = User.objects.get(username="demo_admin")
    finding = services.live_findings(audit).get()
    capa = change(
        audit,
        services.open_capa,
        lead,
        finding=finding,
        title="Review the shift log",
        problem="Two entries refer to the same review.",
    )
    link = FindingLink.objects.get(finding=finding, capa=capa)
    sign_in(page, lead.username, demo.password)
    page.goto(audit_url("finding-withdraw", audit, finding))
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    panel = show_help(page, "finding-withdraw")
    panel.locator("summary").filter(has_text="Rules").click()
    rule = panel.get_by_text("Its links", exact=True).locator("xpath=following-sibling::dd[1]")
    expect(rule).to_contain_text(
        "while the audit is not closed and the nonconformance module is on"
    )
    panel.get_by_role("button", name="Close documentation").click()
    field(dialog, "Reason").fill("The entry was duplicated.")
    dialog.get_by_role("button", name="Withdraw finding", exact=True).click()
    expect(dialog).to_be_hidden()

    sign_in_fresh(page, audit.manager.username, demo)
    for enabled in (False, True):
        modules.set_enabled(
            actor=admin,
            key=services.NC_MODULE,
            enabled=enabled,
            expected_revision=LabModule.objects.get(key=services.NC_MODULE).revision,
            reason="Synthetic laboratory module configuration change.",
        )
        page.goto(audit_url("detail", audit))
        row = page.locator(f"#finding-{finding.number}")
        expect(row).to_contain_text(capa.number)
        remove = row.get_by_role("link", name=f"Remove {capa.number}", exact=True)
        if enabled:
            expect(remove).to_be_visible()
            remove.click()
        else:
            expect(remove).to_have_count(0)
    reason = "The CAPA answers the original finding."
    field(dialog, "Reason").fill(reason)
    dialog.get_by_role("button", name="Remove record", exact=True).click()
    expect(dialog).to_be_hidden()
    link.refresh_from_db()
    assert (link.removed_by_id, link.removal_reason) == (audit.manager_id, reason)
