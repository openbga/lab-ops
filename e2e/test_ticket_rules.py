"""Write a ticket rule using the real condition controls, then try it without a ticket."""

import pytest
from conftest import View
from helpers import field, pick
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def fit(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_ticket_rule_editor_and_trial(page: Page, view: View, sign_in_as):
    from routing.models import Rule, RuleRun

    page.set_viewport_size(
        {"width": (360 if view.theme == "light" else 430) if view.phone else 1280, "height": 880}
    )
    sign_in_as("admin")
    page.goto("/setup/rules/")
    fit(page)
    page.get_by_role("link", name="New ticket rule").first.click()
    dialog = page.get_by_role("dialog")
    name = field(dialog, "Name")
    expect(name).to_be_focused()
    dialog.locator("[data-vr-documentation-toggle]").click()
    expect(page.locator("#vr-documentation")).to_contain_text("Route new tickets")
    page.get_by_role("button", name="Close documentation").click()
    name.fill("Review incoming calls")
    dialog.get_by_role("button", name="Add group").press("Enter")
    expect(field(dialog, "Match within group")).to_be_focused()
    pick(field(dialog, "Field"), value="channel")
    expect(field(dialog, "Comparison")).to_be_focused()
    pick(field(dialog, "Comparison"), value="in")
    expect(dialog.locator("select[name=t1_0_value][multiple]")).to_have_count(1)
    pick(field(dialog, "Value"), value=["phone", "fax"])
    pick(field(dialog, "Set priority"), value="high")
    fit(page)
    dialog.get_by_role("button", name="Create ticket rule").click()
    reason = field(dialog, "Reason")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(name).to_have_value("Review incoming calls")
    reason.fill("Trial routing for the call desk.")
    dialog.get_by_role("button", name="Preview rule").press("Enter")
    expect(dialog.locator("#rule-preview")).to_be_focused()
    expect(dialog.locator("#rule-preview")).to_contain_text("Phone")
    assert not Rule.objects.filter(current__name="Review incoming calls").exists()
    dialog.get_by_role("button", name="Create ticket rule").press("Enter")
    expect(page.get_by_role("heading", name="Review incoming calls")).to_be_visible()
    fit(page)
    page.get_by_role("link", name="Try rules").first.click()
    pick(field(page, "Channel"), value="fax")
    page.get_by_role("button", name="Try rules").click()
    expect(page.get_by_role("region", name="Result", exact=True)).to_contain_text("High")
    expect(page.get_by_role("region", name="Rules checked")).to_contain_text("Matched")
    fit(page)
    assert not RuleRun.objects.filter(rule__current__name="Review incoming calls").exists()
    page.get_by_role("link", name="Review incoming calls").click()
    page.get_by_role("link", name="Edit ticket rule").click()
    pick(field(dialog, "Event"), value="elapsed")
    expect(field(dialog, "Time in state")).to_be_visible()
    expect(dialog.get_by_role("checkbox", name="Team leads")).to_be_visible()
    field(dialog, "Time in state").fill("90")
    field(dialog, "Internal note").fill("Review the queue.")
    dialog.get_by_role("button", name="Remove group 1").click()
    expect(field(dialog, "Match conditions and groups")).to_be_focused()
    expect(field(dialog, "Internal note")).to_have_value("Review the queue.")
    field(dialog, "Reason").fill("Apply to every unassigned ticket.")
    dialog.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Unassigned for 90 minutes", exact=True).first).to_be_visible()
    assert page.console_errors == []


def test_approval_rule_preview_and_trial(page: Page, view: View, sign_in_as):
    from approvals.models import Step
    from locations.models import PerformingLaboratory
    from request_forms.models import RequestTemplate
    from routing.models import RuleRun
    from taxonomy.models import RequestCategory

    sign_in_as("admin")
    template = RequestTemplate.objects.create(
        key="dispatch-review",
        name="Dispatch review",
        category=RequestCategory.objects.filter(parent__isnull=False).first(),
    )
    Step.objects.create(
        template=template, key="office", name="Office review", position=1, preset=True
    )
    PerformingLaboratory.objects.create(code="SAT", name="Satellite office")
    page.goto("/setup/rules/")
    page.get_by_role("link", name="New ticket rule").first.click()
    dialog = page.get_by_role("dialog")
    field(dialog, "Name").fill("Route after review")
    pick(field(dialog, "Event"), value="approval")
    expect(dialog.get_by_text("Each staff decision", exact=False)).to_be_visible()
    dialog.locator("[data-vr-documentation-toggle]").click()
    expect(page.locator("#vr-documentation")).to_contain_text("Route a ticket after a decision")
    page.get_by_role("button", name="Close documentation").click()
    dialog.get_by_role("button", name="Add condition", exact=True).click()
    pick(field(dialog, "Field"), value="approval_outcome")
    pick(field(dialog, "Value"), value="changes")
    pick(field(dialog, "Set priority"), value="urgent")
    field(dialog, "Reason").fill("Send agreed changes for review.")
    dialog.get_by_role("button", name="Preview rule").press("Enter")
    expect(dialog.locator("#rule-preview")).to_contain_text("Approved with changes")
    fit(page)
    dialog.get_by_role("button", name="Create ticket rule").click()
    expect(page.get_by_role("heading", name="Route after review")).to_be_visible()
    page.get_by_role("link", name="Try rules").first.click()
    expect(field(page, "Approval outcome")).to_have_count(0)
    pick(field(page, "Event"), value="approval")
    pick(field(page, "Approval outcome"), value="changes")
    pick(field(page, "Approval step key"), value="office")
    pick(field(page, "Performing laboratory"), label="Satellite office")
    page.get_by_role("button", name="Try rules").click()
    expect(page.get_by_role("region", name="Result", exact=True)).to_contain_text("Urgent")
    expect(page.get_by_role("region", name="Rules checked")).to_contain_text("Matched")
    assert not RuleRun.objects.filter(event="approval").exists()
    fit(page)
    assert page.console_errors == []
