"""Exercise the finding-class chooser and the corrected audit steps in Chromium."""

import re

import pytest
from helpers import field, native_select, sign_in
from playwright.sync_api import expect
from test_review_audits_round1_browser import audit_url, change, independent_supervisor, show_help
from test_review_audits_round2_browser import finish_checklist

from accounts.models import User
from core import modules
from core.models import LabModule
from internal_audits import services
from internal_audits.forms import RECORDED_ACTION
from internal_audits.models import Audit, AuditStatus

pytestmark = pytest.mark.django_db(transaction=True)


def set_classes(lead, action, other):
    services.save_settings(
        actor=lead,
        expected_revision=services.current_settings().revision,
        action_classes="\n".join(action),
        other_classes="\n".join(other),
        reason="Apply the revised classification list.",
    )


@pytest.fixture
def moved(demo):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    finding = services.live_findings(audit).get()
    assert finding.needs_action
    set_classes(lead, ["Verification required", "Critical"], ["Improvement", finding.finding_class])
    return audit, lead, finding


def class_control(page, demo, audit, lead, finding):
    sign_in(page, lead.username, demo.password)
    page.goto(audit_url("finding-edit", audit, finding))
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    control = field(dialog, "Class")
    select = native_select(control)
    control.focus()
    control.press("Enter")
    return dialog, control, select


def test_keyboard_can_keep_or_change_the_rule_for_a_moved_class(page, demo, moved, view):
    audit, lead, finding = moved
    dialog, control, select = class_control(page, demo, audit, lead, finding)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    groups = dialog.locator(".ts-dropdown-content .optgroup:visible")
    assert groups.locator(".optgroup-header").all_text_contents() == [
        RECORDED_ACTION,
        "Needs corrective action",
        "Needs no corrective action",
    ]
    assert groups.nth(1).get_by_role("option").all_text_contents() == [
        "Verification required",
        "Critical",
    ]
    assert groups.nth(2).get_by_role("option").all_text_contents() == [
        "Improvement",
        finding.finding_class,
    ]
    expect(select).to_have_value(services.class_choice(finding.finding_class, True))
    control.press("Escape")
    wording = "Synthetic equipment records checked against the retained originals."
    field(dialog, "Evidence").fill(wording)
    field(dialog, "Reason").fill("Clarify the evidence collected.")
    dialog.get_by_role("button", name="Save finding", exact=True).click()
    expect(dialog).to_be_hidden()
    finding.refresh_from_db()
    assert (finding.evidence, finding.needs_action) == (wording, True)

    page.goto(audit_url("finding-edit", audit, finding))
    control = field(dialog, "Class")
    select = native_select(control)
    control.focus()
    control.press("Enter")
    # The two choices have the same ordinary name. Type-ahead moves to the next matching
    # option after the active historical choice in this short list.
    control.press(finding.finding_class[0].lower())
    current = groups.nth(2).get_by_role("option", name=finding.finding_class, exact=True)
    expect(current).to_have_class(re.compile(r"\bactive\b"))
    control.press("Enter")
    expect(select).to_have_value(services.class_choice(finding.finding_class, False))
    field(dialog, "Response due").fill("")
    field(dialog, "Reason").fill("Clarify the evidence collected.")
    dialog.get_by_role("button", name="Save finding", exact=True).click()
    expect(dialog).to_be_hidden()
    finding.refresh_from_db()
    assert (finding.finding_class, finding.needs_action, finding.respond_by) == (
        "Minor nonconformity",
        False,
        None,
    )


def test_accessible_options_distinguish_the_recorded_and_current_action_rule(page, demo, moved):
    audit, lead, finding = moved
    dialog, _, _ = class_control(page, demo, audit, lead, finding)
    named_class = dialog.get_by_role("option", name=re.compile(re.escape(finding.finding_class)))
    expect(named_class).to_have_count(2)
    # Read Chromium's accessible names, descriptions and group ancestry for the two options.
    # A named group, a qualified option name or its description can convey the distinction.
    session = page.context.new_cdp_session(page)
    try:
        nodes = session.send("Accessibility.getFullAXTree")["nodes"]
    finally:
        session.detach()
    by_id = {node["nodeId"]: node for node in nodes}
    choices = []
    for option in nodes:
        name = option.get("name", {}).get("value", "")
        if option["role"]["value"] != "option" or finding.finding_class not in name:
            continue
        labels = [name, option.get("description", {}).get("value", "")]
        parent = by_id.get(option.get("parentId"))
        while parent and parent["role"]["value"] != "listbox":
            if parent["role"]["value"] == "group":
                labels.append(parent.get("name", {}).get("value", ""))
            parent = by_id.get(parent.get("parentId"))
        choices.append(" ".join(text for text in labels if text))
    assert len(choices) == 2
    assert choices[0] != choices[1], f"Chromium exposes identical class choices: {choices}"


def test_searchable_class_menu_preserves_lab_order_when_the_current_class_is_still_listed(
    page, demo
):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    finding = services.live_findings(audit).get()
    before = ["Level Zeta", "Level Beta", "Level Tango", "Level Alpha", "Level Delta"]
    after = ["Level Lima", "Level Echo"]
    set_classes(lead, [*before, finding.finding_class, *after], ["Observation"])
    sign_in(page, lead.username, demo.password)
    page.goto(audit_url("finding-edit", audit, finding))
    dialog = page.locator("#vr-form-dialog")
    control = field(dialog, "Class")
    select = native_select(control)
    control.click()
    group = dialog.locator(".optgroup:visible").filter(
        has=page.get_by_text("Needs corrective action", exact=True)
    )
    expect(group).to_be_visible()
    assert group.get_by_role("option").all_text_contents() == [
        *before,
        finding.finding_class,
        *after,
    ]
    search = dialog.get_by_role("textbox", name="Filter options")
    search.fill("Level Lima")
    expect(group.get_by_role("option")).to_have_count(1)
    search.press("Enter")
    expect(select).to_have_value(services.class_choice("Level Lima", True))
    field(dialog, "Reason").fill("Clarify the evidence collected.")
    dialog.get_by_role("button", name="Save finding", exact=True).click()
    expect(dialog).to_be_hidden()
    finding.refresh_from_db()
    assert (finding.finding_class, finding.needs_action) == ("Level Lima", True)


def test_start_help_and_signing_preview_match_the_steps_of_an_unanswered_checklist(page, demo):
    audit = Audit.objects.get(status=AuditStatus.PLANNED)
    lead = User.objects.get(username="demo_supervisor")
    sign_in(page, lead.username, demo.password)
    page.goto(audit_url("start", audit))
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    help_panel = show_help(page, "start")
    expect(help_panel.get_by_role("region", name="Common tasks")).to_contain_text(
        "the report needs every statement and every answer"
    )
    help_panel.get_by_role("button", name="Close documentation").click()
    field(dialog, "Reason").fill("The audit team is ready to begin.")
    dialog.get_by_role("button", name="Start audit", exact=True).click()
    expect(dialog).to_be_hidden()
    audit.refresh_from_db()
    assert audit.status == AuditStatus.IN_PROGRESS
    expect(page.get_by_role("region", name="Report")).to_contain_text(
        "Every auditor makes their statement"
    )
    change(audit, services.state_independence, lead, reason="Checked another team member's work.")
    page.reload()
    expect(page.get_by_role("region", name="Report")).to_contain_text("Answer every question")
    finish_checklist(audit, lead)
    page.reload()
    page.get_by_role("link", name="Prepare report", exact=True).click()
    field(dialog, "Summary and conclusions").fill("The planned checks were completed.")
    field(dialog, "Reason").fill("The team has completed its review.")
    dialog.get_by_role("button", name="Save report", exact=True).click()
    expect(dialog).to_be_hidden()
    signer = independent_supervisor(demo)
    page.context.clear_cookies()
    sign_in(page, signer.username, demo.password)
    page.goto(audit_url("detail", audit))
    page.get_by_role("link", name="Sign report", exact=True).click()
    shown = dialog.get_by_role("group", name="What you sign")
    started = services.report_facts(audit)["audit"]["started_at"]
    started_label = shown.locator("dt").filter(has_text=re.compile("^Started$"))
    expect(started_label.locator("xpath=following-sibling::dd")).to_have_text(started)
    expect(shown).to_contain_text("The planned checks were completed.")
    field(dialog, "Your username").fill(signer.username)
    field(dialog, "Your password").fill(demo.password)
    expect(dialog.get_by_role("group", name="Changes since the last signature")).to_be_visible()
    field(dialog, "Reason").fill("The findings support the report.")
    dialog.get_by_role("button", name="Sign report", exact=True).click()
    expect(dialog).to_be_hidden()
    audit.refresh_from_db()
    assert audit.status == AuditStatus.REPORTED


def test_withdrawal_help_states_when_a_linked_record_can_be_removed(page, demo):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    finding = services.live_findings(audit).get()
    capa = change(
        audit,
        services.open_capa,
        lead,
        finding=finding,
        title="Synthetic shift log review",
        problem="The same shift was counted twice.",
        reason="Plan corrective action.",
    )
    modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key=services.NC_MODULE,
        enabled=False,
        expected_revision=LabModule.objects.get(key=services.NC_MODULE).revision,
        reason="Synthetic change to which modules this laboratory uses.",
    )
    sign_in(page, lead.username, demo.password)
    page.goto(audit_url("finding-withdraw", audit, finding))
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    help_panel = show_help(page, "finding-withdraw")
    help_panel.locator("summary").filter(has_text="Rules").click()
    rule = (
        help_panel.locator("dt")
        .filter(has_text=re.compile(r"^Its links$"))
        .locator("xpath=following-sibling::dd")
        .inner_text()
    )
    help_panel.get_by_role("button", name="Close documentation").click()
    field(dialog, "Reason").fill("The review is already documented in another finding.")
    dialog.get_by_role("button", name="Withdraw finding", exact=True).click()
    expect(dialog).to_be_hidden()
    on_finding = page.locator(f"#finding-{finding.number}")
    expect(on_finding).to_contain_text(capa.number)
    expect(on_finding.get_by_role("link", name=f"Remove {capa.number}", exact=True)).to_have_count(
        0
    )
    assert "nonconformance module" in rule.lower(), (
        f"Withdraw help allows removal whenever the audit is not closed, "
        f"even with the nonconformance module off: {rule}"
    )
