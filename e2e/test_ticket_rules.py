"""Write a ticket rule using the real condition controls, then try it without a ticket."""

import secrets

import pytest
from conftest import View
from helpers import field, make_user, pick, sign_in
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
    dialog.get_by_role("button", name="Grouped rows").press("Enter")
    dialog.get_by_role("button", name="Add group").press("Enter")
    expect(field(dialog, "Match within group")).to_be_focused()
    pick(field(dialog, "Field"), value="channel")
    expect(field(dialog, "Comparison")).to_be_focused()
    pick(field(dialog, "Comparison"), value="in")
    expect(dialog.locator("select[name=t1_0_value][multiple]")).to_have_count(1)
    pick(field(dialog, "Value"), value=["phone", "fax"])
    expect(field(dialog, "Value")).to_have_attribute("aria-expanded", "false")
    dialog.get_by_role("button", name="Add condition to group 1").click()
    join = dialog.locator("[data-rule-join=group1]")
    expect(join.get_by_text("OR", exact=True)).to_be_visible()
    pick(field(dialog, "Match within group"), value="all")
    expect(join.get_by_text("AND", exact=True)).to_be_visible()
    expect(join.get_by_text("OR", exact=True)).to_be_hidden()
    dialog.get_by_role("button", name="Add condition", exact=True).click()
    expect(dialog.locator("[data-rule-join=group0] span:visible")).to_have_text("AND")
    pick(field(dialog, "Match conditions and groups"), value="any")
    expect(dialog.locator("[data-rule-join=group0] span:visible")).to_have_text("OR")
    expect(join.get_by_text("AND", exact=True)).to_be_visible()
    dialog.get_by_role("button", name="Remove condition 1", exact=True).click()
    expect(dialog.locator("[data-rule-join=group0]")).to_have_count(0)
    dialog.get_by_role("button", name="Remove condition 2 in group 1").click()
    pick(field(dialog, "Match conditions and groups"), value="all")
    dialog.get_by_role("button", name="Set priority", exact=True).press("Enter")
    expect(field(dialog, "Set priority")).to_be_focused()
    pick(field(dialog, "Set priority"), value="high")
    expect(dialog.get_by_role("button", name="Look up in decision table")).to_have_count(0)
    dialog.get_by_role("button", name="Preview rule").click()
    expect(dialog.locator("#rule-preview")).to_be_focused()
    expect(dialog.locator("#rule-preview")).to_contain_text("High")
    pick(field(dialog, "Set priority"), value="urgent")
    expect(dialog.locator("#rule-preview")).to_be_hidden()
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
    dialog.get_by_role("button", name="Grouped rows").click()
    dialog.get_by_role("button", name="Remove Set priority").press("Enter")
    expect(dialog.locator("#rule-actions")).to_be_focused()
    page.keyboard.press("Escape")
    keep = page.get_by_role("button", name="Keep editing", exact=True)
    expect(keep).to_be_focused()
    keep.click()
    expect(dialog.get_by_role("button", name="Set priority", exact=True)).to_be_visible()
    pick(field(dialog, "Event"), value="elapsed")
    expect(field(dialog, "Time in state")).to_be_visible()
    field(dialog, "Time in state").fill("90")
    dialog.get_by_role("button", name="Notify by role").press("Enter")
    expect(dialog.get_by_role("checkbox", name="Assignee")).to_be_focused()
    dialog.get_by_role("checkbox", name="Team leads").check()
    dialog.get_by_role("button", name="Internal note").click()
    expect(field(dialog, "Internal note")).to_be_focused()
    field(dialog, "Internal note").fill("Review the queue.")
    dialog.get_by_role("button", name="Remove Notify by role").click()
    expect(dialog.locator("#rule-actions")).to_be_focused()
    expect(dialog.get_by_role("checkbox", name="Team leads")).to_have_count(0)
    dialog.get_by_role("button", name="Remove group 1").click()
    expect(field(dialog, "Match conditions and groups")).to_be_focused()
    expect(field(dialog, "Internal note")).to_have_value("Review the queue.")
    field(dialog, "Reason").fill("Apply to every unassigned ticket.")
    dialog.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Unassigned for 90 minutes", exact=True).first).to_be_visible()
    revision = Rule.objects.get(current__name="Review incoming calls").current
    assert not revision.priority and not revision.notify and revision.note == "Review the queue."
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
    expect(dialog.locator("select[name=t0_0_field] optgroup").first).to_have_attribute(
        "label", "Approval decision"
    )
    pick(field(dialog, "Field"), value="approval_outcome")
    pick(field(dialog, "Value"), value="changes")
    dialog.get_by_role("button", name="Add action", exact=True).click()
    dialog.get_by_role("button", name="Set priority", exact=True).click()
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


def test_condition_rows_fit_a_right_to_left_dialog(page: Page):
    from core import preferences
    from core.models import UserPreference
    from routing.services import create_rule

    password = secrets.token_urlsafe(18)
    admin = make_user("rule-author", password, "admin")
    UserPreference.objects.create(user=admin, key=preferences.LANGUAGE_KEY, value="ar")
    rule = create_rule(
        actor=admin,
        name="Review calls",
        conditions={"all": [{"field": "channel", "op": "eq", "value": "phone"}]},
        priority="high",
        reason="Route incoming calls.",
    )
    sign_in(page, admin.username, password)
    page.goto(f"/setup/rules/{rule.pk}/edit/")
    expect(page.locator("html")).to_have_attribute("dir", "rtl")
    dialog = page.get_by_role("dialog")
    expect(dialog.locator("input[name=name]")).to_be_focused()
    for width in (1280, 360, 430):
        page.set_viewport_size({"width": width, "height": 840})
        dialog.locator("[data-rule-view=tree]").click()
        expect(dialog.locator("[data-rule-leaf]")).to_be_visible()
        assert dialog.locator("#vr-form-content").evaluate("el => el.scrollWidth <= el.clientWidth")
        dialog.locator("[data-rule-view=rows]").click()
        expect(dialog.locator("button[value=remove-0-0]")).to_be_in_viewport()
        assert dialog.locator("#vr-form-content").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert not page.console_errors


def test_logic_tree_and_sample_share_the_draft(page: Page, view: View):
    from routing.models import RuleRun
    from routing.services import create_rule

    password = secrets.token_urlsafe(18)
    admin = make_user("visual-editor", password, "admin")
    rule = create_rule(
        actor=admin,
        name="Review calls and faxes",
        event="client_reply",
        conditions={
            "all": [
                {"field": "channel", "op": "in", "value": ["phone", "fax"]},
                {
                    "any": [
                        {"field": "priority", "op": "eq", "value": "high"},
                        {"field": "priority", "op": "eq", "value": "urgent"},
                    ]
                },
            ]
        },
        priority="urgent",
        notify=["leads"],
        reason="Review incoming calls.",
    )
    sign_in(page, admin.username, password)
    page.goto(f"/setup/rules/{rule.pk}/edit/")
    dialog = page.get_by_role("dialog")
    tree = dialog.get_by_role("button", name="Inspector")
    rows = dialog.get_by_role("button", name="Grouped rows")
    expect(tree).to_have_attribute("aria-pressed", "true")
    leaf = dialog.locator("[data-rule-leaf=t0_0_field]")
    expect(leaf).to_contain_text("Phone, Fax")
    leaf.press("Enter")
    expect(field(dialog, "Field")).to_be_focused()
    pick(field(dialog, "Comparison"), value="eq")
    expect(field(dialog, "Value")).to_be_focused()
    expect(dialog.locator("select[name=t0_0_op]")).to_have_value("eq")
    expect(dialog.locator("select[name=t0_0_value]")).to_have_value("")
    pick(field(dialog, "Value"), value="phone")
    dialog.get_by_role("button", name="Done").press("Enter")
    expect(leaf).to_be_focused()
    expect(leaf).to_contain_text("Phone")
    expect(leaf).not_to_contain_text("Fax")
    sample = dialog.locator("[data-rule-check]")
    sample.get_by_text("Test conditions").press("Enter")
    status = sample.get_by_role("status")
    pick(field(sample, "Channel"), value="fax")
    pick(field(sample, "Priority"), value="urgent")
    expect(status).to_have_text("This sample does not match.")
    expect(leaf.locator("[data-match=false]")).to_be_visible()
    outer = dialog.locator("[data-rule-gate=group0]")
    outer.press("Enter")
    expect(status).to_have_text("This sample matches.")
    rows.press("Enter")
    expect(dialog.locator("select[name=group0]")).to_have_value("any")
    expect(dialog.locator("select[name=t0_0_value]")).to_have_value("phone")
    expect(dialog.locator(".vr-rule-condition [data-match=true]:visible")).to_have_count(1)
    pick(field(dialog, "Match within group"), value="all")
    expect(status).to_have_text("This sample does not match.")
    tree.press("Enter")
    expect(outer).to_have_attribute("data-logic", "any")
    expect(dialog.locator("[data-rule-gate=group1]")).to_have_attribute("data-logic", "all")
    dialog.get_by_role("button", name="Add condition to group 1").press("Enter")
    expect(dialog.locator("select[name=t1_2_field] + .ts-wrapper [role=combobox]")).to_be_focused()
    expect(status).to_have_text("Complete the conditions to test them.")
    expect(sample.locator("select[name=sample-channel]")).to_have_value("fax")
    dialog.get_by_role("button", name="Remove condition 3 in group 1").click()
    expect(status).to_have_text("This sample does not match.")
    dialog.get_by_role("button", name="Preview rule").press("Enter")
    expect(dialog.locator("#rule-preview")).to_be_focused()
    expect(dialog.locator("#rule-preview")).to_contain_text(" or ")
    expect(status).to_have_text("This sample does not match.")
    fit(page)
    assert not RuleRun.objects.exists()
    assert rule.revisions.count() == 1
    assert not page.console_errors


def test_new_tree_reveals_incomplete_conditions_and_recovers(page: Page):
    from routing.models import Rule

    password = secrets.token_urlsafe(18)
    admin = make_user("condition-author", password, "admin")
    sign_in(page, admin.username, password)
    page.goto("/setup/rules/new/")
    dialog = page.get_by_role("dialog")
    field(dialog, "Name").fill("Review phone calls")
    dialog.get_by_role("button", name="Add group").press("Enter")
    expect(field(dialog, "Field")).to_be_focused()
    pick(field(dialog, "Field"), value="channel")
    expect(field(dialog, "Comparison")).to_be_focused()
    dialog.get_by_role("button", name="Done").click()
    dialog.get_by_role("button", name="Add action", exact=True).click()
    dialog.get_by_role("button", name="Set priority", exact=True).click()
    pick(field(dialog, "Set priority"), value="high")
    dialog.get_by_role("button", name="Preview rule").click()
    expect(field(dialog, "Value")).to_be_focused()
    expect(dialog.get_by_role("button", name="Grouped rows")).to_have_attribute(
        "aria-pressed", "true"
    )
    pick(field(dialog, "Value"), value="phone")
    dialog.get_by_role("button", name="Inspector").click()
    expect(dialog.locator("[data-rule-leaf]")).to_contain_text("Phone")
    field(dialog, "Reason").fill("Route calls to the priority queue.")
    dialog.get_by_role("button", name="Create ticket rule").click()
    expect(page.get_by_role("heading", name="Review phone calls")).to_be_visible()
    assert Rule.objects.get().current.conditions == {
        "all": [{"any": [{"field": "channel", "op": "eq", "value": "phone"}]}]
    }
    assert not page.console_errors


@pytest.mark.parametrize(
    "scripts",
    [True, pytest.param(False, marks=pytest.mark.browser_context_args(java_script_enabled=False))],
)
def test_large_rule_can_still_be_previewed_and_saved(page: Page, scripts, monkeypatch):
    from core.countries import COUNTRIES
    from locations.models import PerformingLaboratory
    from routing.services import create_rule
    from teams.models import Team

    password = secrets.token_urlsafe(18)
    admin = make_user("regional-editor", password, "admin")
    PerformingLaboratory.objects.create(code="SAT", name="Satellite office")
    team = Team.objects.create(name="Regional desk", slug="regional-desk")
    # Before the action picker, previewing this rule without scripts submitted
    # exactly 1,000 fields. One hidden input per action broke both preview and save.
    codes = [code for code, _ in COUNTRIES]
    conditions = {
        "any": [{"field": "country", "op": "in", "value": codes[i : i + 55]} for i in range(17)]
    }
    notify = ["leads", f"staff:{admin.pk}"]
    rule = create_rule(
        actor=admin,
        name="Regional calls",
        event="client_reply",
        conditions=conditions,
        team=team,
        priority="high",
        note="Check the team.",
        notify=notify,
        reason="Triage.",
    )
    sign_in(page, admin.username, password)
    page.goto(f"/setup/rules/{rule.pk}/edit/")
    form = page.locator("#rule-editor")
    if scripts:
        expect(field(form, "Name")).to_be_focused()
    field(form, "Name").fill("Regional requests")
    field(form, "Reason").fill("Clarify the name.")
    if scripts:
        sample = form.locator("[data-rule-check]")
        sample.get_by_text("Test conditions").click()
        pick(field(sample, "Country"), value=codes[0])
        expect(sample.get_by_role("status")).to_have_text("This sample matches.")
    form.get_by_role("button", name="Preview rule").click()
    expect(form.locator("#rule-preview")).to_contain_text("Regional requests")
    form.get_by_role("button", name="Save changes").click()
    expect(page.get_by_role("heading", name="Regional requests")).to_be_visible()
    rule.refresh_from_db()
    assert rule.current.conditions == conditions
    assert rule.current.team == team and rule.current.priority == "high"
    assert rule.current.note == "Check the team." and rule.current.notify == notify
    if not scripts:
        # Losing one choice per list must leave room for the confirmation
        # even when the original form used every one of Django's 1,000 fields.
        retired = codes[16]
        monkeypatch.setattr("routing.fields.COUNTRIES", [c for c in COUNTRIES if c[0] != retired])
        page.goto(f"/setup/rules/{rule.pk}/edit/")
        reviews = form.get_by_role("checkbox", name="Remove unavailable choices")
        expect(reviews).to_have_count(17)
        for review in reviews.all():
            review.check()
        field(form, "Reason").fill("Retire one destination.")
        form.get_by_role("button", name="Save changes").click()
        expect(page.get_by_role("heading", name="Regional requests")).to_be_visible()
        rule.refresh_from_db()
        assert all(retired not in test["value"] for test in rule.current.conditions["any"])
    assert not page.console_errors


def test_large_sample_works_for_draft_and_published_rules(page: Page):
    from request_forms.models import Catalog, CatalogItem, FieldKind, RequestTemplate, TemplateField
    from routing.services import create_rule
    from taxonomy.models import RequestCategory

    password = secrets.token_urlsafe(18)
    admin = make_user("sample-editor", password, "admin")
    catalog = Catalog.objects.create(name="Kits", key="kits")
    items = CatalogItem.objects.bulk_create(
        [CatalogItem(catalog=catalog, name=f"Kit {i:03}") for i in range(501)]
    )
    group = RequestCategory.objects.create(key="service", name="Service")
    category = RequestCategory.objects.create(parent=group, key="supply", name="Supply")
    template = RequestTemplate.objects.create(key="orders", name="Orders", category=category)
    answer = TemplateField.objects.create(
        template=template, key="kits", label="Kits", kind=FieldKind.ITEMS, catalog=catalog
    )
    ids = [str(item.pk) for item in items]
    key = f"to.answer.{answer.pk}"
    rule = create_rule(
        actor=admin,
        name="Check kit orders",
        event="answer",
        conditions={"all": [{"field": key, "op": "eq", "value": ids[-1]}]},
        priority="high",
        reason="Review kit changes.",
    )
    sign_in(page, admin.username, password)
    page.goto(f"/setup/rules/{rule.pk}/edit/")
    form = page.locator("#rule-editor")
    expect(field(form, "Name")).to_be_focused()
    field(form, "Name").fill("Check changed orders")
    field(form, "Reason").fill("Clarify the name.")
    sample = form.locator("[data-rule-check]")
    sample.get_by_text("Test conditions").press("Enter")
    # The two sides of an answer change together exceed Django's 1,000-field limit.
    before = sample.locator(f'select[name="sample-from.answer.{answer.pk}"]')
    after = sample.locator(f'select[name="sample-{key}"]')
    before.evaluate("(el, ids) => el.tomselect.setValue(ids)", ids[:-1])
    after.evaluate("(el, ids) => el.tomselect.setValue(ids)", ids)
    expect(sample.get_by_role("status")).to_have_text("This sample matches.")
    form.get_by_role("button", name="Preview rule").click()
    expect(form.locator("#rule-preview")).to_contain_text("Check changed orders")
    expect(before).to_have_values(ids[:-1])
    expect(after).to_have_values(ids)
    form.get_by_role("button", name="Save changes").click()
    expect(page.get_by_role("heading", name="Check changed orders")).to_be_visible()
    rule.refresh_from_db()
    assert rule.current.conditions == {
        "all": [{"field": key, "kind": "items", "op": "eq", "value": ids[-1]}]
    }

    # The same change must also work against the published list.
    page.get_by_role("link", name="Try rules").first.click()
    pick(field(page, "Event"), value="answer")
    old = page.locator(f'select.tomselected[name="from.answer.{answer.pk}"]')
    new = page.locator(f'select.tomselected[name="{key}"]')
    old.evaluate("(el, ids) => el.tomselect.setValue(ids)", ids[:-1])
    new.evaluate("(el, ids) => el.tomselect.setValue(ids)", ids)
    page.get_by_role("button", name="Try rules").press("Enter")
    expect(page.get_by_role("region", name="Result", exact=True)).to_contain_text("High")
    expect(page.get_by_role("region", name="Rules checked")).to_contain_text("Matched")
    expect(old).to_have_values(ids[:-1])
    expect(new).to_have_values(ids)
    assert not rule.runs.exists()
    assert not page.console_errors


@pytest.fixture
def supply_rule(page: Page):
    from request_forms.models import FieldKind, RequestTemplate, TemplateField
    from routing.services import create_rule
    from taxonomy.models import RequestCategory

    password = secrets.token_urlsafe(18)
    admin = make_user("supply-editor", password, "admin")
    group = RequestCategory.objects.create(key="service", name="Service")
    category = RequestCategory.objects.create(parent=group, key="supply", name="Supply")
    template = RequestTemplate.objects.create(key="orders", name="Orders", category=category)
    answer = TemplateField.objects.create(
        template=template,
        key="supplies",
        label="Supplies",
        kind=FieldKind.MULTIPLE_CHOICE,
        choices=["Box, small", "Box", "small", 'Pack "A"'],
    )
    key = f"answer.{answer.pk}"
    rule = create_rule(
        actor=admin,
        name="Route supply orders",
        event="created",
        conditions={
            "any": [
                {"field": key, "op": "in", "value": ["Box, small"]},
                {"field": key, "op": "in", "value": ["Box", "small"]},
            ]
        },
        priority="high",
        reason="Review supplies.",
    )
    sign_in(page, admin.username, password)
    return admin, answer, rule


def test_choice_boundaries_in_tree_and_preview(page: Page, supply_rule):
    _, _, rule = supply_rule
    page.goto(f"/setup/rules/{rule.pk}/edit/")
    dialog = page.get_by_role("dialog")
    labels = dialog.locator("[data-rule-leaf] strong")
    expect(labels).to_have_text(['"Box, small"', "Box, small"])
    dialog.locator("[data-rule-leaf]").first.press("Enter")
    pick(field(dialog, "Value"), label='Pack "A"')
    dialog.get_by_role("button", name="Done").press("Enter")
    selected = '"Box, small", "Pack ""A"""'
    expect(labels.first).to_have_text(selected)
    dialog.get_by_role("button", name="Preview rule").press("Enter")
    expect(dialog.locator("#rule-preview")).to_contain_text(selected)
    expect(dialog.locator("select[name=t0_0_value]")).to_have_values(["Box, small", 'Pack "A"'])
    assert not page.console_errors


def test_preview_does_not_turn_an_invalid_sample_into_a_match(page: Page, supply_rule):
    from request_forms.services import update_field

    admin, answer, rule = supply_rule
    page.goto(f"/setup/rules/{rule.pk}/edit/")
    dialog = page.get_by_role("dialog")
    sample = dialog.locator("[data-rule-check]")
    sample.get_by_text("Test conditions").press("Enter")
    status = sample.get_by_role("status")
    expect(status).to_have_text("This sample does not match.")
    update_field(
        actor=admin,
        field_id=answer.pk,
        expected_revision=answer.revision,
        choices=["Box, small", "Box", "small"],
        reason="Retire a pack while the editor is open.",
    )
    choice = sample.locator("select[data-rule-sample]")
    pick(choice, value=["Box", 'Pack "A"'])
    expect(status).to_have_text("Check the sample values.")
    dialog.get_by_role("button", name="Preview rule").press("Enter")
    expect(dialog.locator("#rule-preview")).to_be_visible()
    expect(status).to_have_text("Check the sample values.")
    expect(sample.locator(".ts-control")).to_contain_text("Remove unavailable choices")
    sample.get_by_role("combobox").press("Backspace")
    expect(choice).to_have_values(["Box"])
    expect(status).to_have_text("This sample matches.")
    assert rule.revisions.count() == 1
    assert not page.console_errors


def test_rule_editor_requires_review_before_dropping_a_choice(page: Page, supply_rule):
    from request_forms.services import update_field

    admin, answer, rule = supply_rule
    update_field(
        actor=admin,
        field_id=answer.pk,
        expected_revision=answer.revision,
        choices=["Box, small", "Box"],
        reason="Retire the separate size option.",
    )
    page.goto(f"/setup/rules/{rule.pk}/edit/")
    dialog = page.get_by_role("dialog")
    confirm = field(dialog, "Remove unavailable choices")
    expect(confirm).to_be_visible()
    expect(confirm).not_to_be_checked()
    expect(dialog.locator("select[name=t0_1_value]")).to_have_values(["Box"])
    comparison = dialog.locator("select[name=t0_1_op]")
    pick(comparison, value="eq")
    expect(dialog.locator("select[name=t0_1_value]:not([multiple])")).to_have_value("Box")
    pick(comparison, value="in")
    expect(dialog.locator("select[name=t0_1_value][multiple]")).to_have_values(["Box"])
    expect(confirm).to_be_visible()
    expect(confirm).not_to_be_checked()
    field(dialog, "Name").fill("Check supply orders")
    field(dialog, "Reason").fill("Update the name.")
    save = dialog.get_by_role("button", name="Save changes")
    save.press("Enter")
    expect(confirm).to_be_focused()
    assert rule.revisions.count() == 1
    confirm.press("Space")
    save.press("Enter")
    expect(page.get_by_role("heading", name="Check supply orders")).to_be_visible()
    rule.refresh_from_db()
    assert [test["value"] for test in rule.current.conditions["any"]] == [["Box, small"], ["Box"]]
    assert not page.console_errors


def test_rule_rename_keeps_unavailable_recipients_until_removed(page: Page):
    from routing.services import create_rule

    password = secrets.token_urlsafe(18)
    admin = make_user("desk-lead", password, "admin")
    recipient = make_user("former-recipient", password, "technical")
    rule = create_rule(
        actor=admin,
        name="Notify the desk",
        event="client_reply",
        conditions={"all": []},
        notify=[f"staff:{admin.pk}", f"staff:{recipient.pk}"],
        reason="Follow up on replies.",
    )
    recipient.is_active = False
    recipient.save(update_fields=["is_active"])
    sign_in(page, admin.username, password)
    page.goto(f"/setup/rules/{rule.pk}/edit/")
    dialog = page.get_by_role("dialog")
    field(dialog, "Name").fill("Notify the front desk")
    field(dialog, "Reason").fill("Clarify the name.")
    save = dialog.get_by_role("button", name="Save changes")
    save.press("Enter")
    picker = field(dialog, "Notify named staff")
    expect(picker).to_be_focused()
    expect(dialog.locator(".vr-rule-action")).to_contain_text("Unavailable recipients")
    assert rule.revisions.count() == 1
    picker.press("Backspace")
    expect(dialog.locator("select[name=staff]")).to_have_values([str(admin.pk)])
    save.press("Enter")
    expect(page.get_by_role("heading", name="Notify the front desk")).to_be_visible()
    rule.refresh_from_db()
    assert rule.current.notify == [f"staff:{admin.pk}"]
    assert not page.console_errors


def test_inspector_joins_triggers_and_emails_after_routing(page: Page, view: View):
    from routing.models import RuleRun
    from routing.services import create_rule
    from taxonomy.models import RequestCategory
    from teams.models import Team

    password = secrets.token_urlsafe(18)
    admin = make_user("pickup-editor", password, "admin")
    team = Team.objects.create(name="Courier services", slug="couriers")
    group = RequestCategory.objects.create(key="supplies", name="Supplies and logistics")
    category = RequestCategory.objects.create(
        key="pickup", name="Pickup or missed pickup", parent=group
    )
    rule = create_rule(
        actor=admin,
        name="Route portal pickups",
        conditions={
            "all": [
                {"field": "channel", "op": "eq", "value": "portal"},
                {"field": "category", "op": "eq", "value": str(category.pk)},
            ]
        },
        team=team,
        reason="Route pickup requests to the couriers.",
    )
    sign_in(page, admin.username, password)
    before = rule.current
    page.goto(f"/setup/rules/{rule.pk}/edit/")
    dialog = page.get_by_role("dialog")
    tree = dialog.locator(".vr-rule-tree")
    expect(tree.locator("[data-rule-event]")).to_contain_text("Ticket raised")
    tree.get_by_role("button", name="Add trigger").press("Enter")
    event = dialog.locator("#trigger-trigger1_event")
    expect(field(event, "Event")).to_be_focused()
    pick(field(event, "Event"), value="priority")
    expect(event.locator("select[name=trigger1_value]")).to_have_value("any")
    expect(event.locator("select[name=trigger1_field]")).to_have_count(0)
    pick(field(event, "Changes to"), value="urgent")
    second = tree.locator("[data-rule-event=trigger1_event]")
    expect(second).to_contain_text("Priority changed to")
    expect(second).to_contain_text("Urgent")
    tree.get_by_role("button", name="Add action", exact=True).click()
    dialog.get_by_role("button", name="Notify by role").press("Enter")
    dialog.get_by_role("checkbox", name="Team leads").check()
    notice = tree.locator("[data-rule-action=notify]")
    expect(notice).to_contain_text("Team leads")
    expect(tree.locator("[data-rule-action]")).to_have_count(2)
    tree.locator("[data-rule-action=team]").click()
    expect(field(dialog, "Set team")).to_be_focused()
    second.press("Enter")
    expect(field(event, "Event")).to_be_focused()
    fit(page)
    expect(tree.locator("[data-rule-leaf]")).to_have_count(2)
    tree.get_by_role("button", name="Remove condition 1", exact=True).click()
    expect(tree.locator("[data-rule-leaf]")).to_have_count(1)
    field(dialog, "Reason").fill("Notify leads about pickup routing and escalations.")
    dialog.get_by_role("button", name="Preview rule").click()
    preview = dialog.locator("#rule-preview")
    expect(preview).to_contain_text("Ticket raised or")
    expect(preview).to_contain_text("Urgent")
    expect(preview).to_contain_text("Team leads")
    assert not RuleRun.objects.filter(rule=rule).exists()
    dialog.get_by_role("button", name="Save changes").click()
    expect(page.get_by_role("heading", name=before.name)).to_be_visible()
    rule.refresh_from_db()
    assert rule.current.team_id == team.pk
    assert rule.current.notify == ["leads"]
    assert rule.current.triggers == [
        {"event": "created"},
        {"event": "priority", "condition": {"field": "to.priority", "op": "eq", "value": "urgent"}},
    ]
    page.get_by_role("link", name="Edit ticket rule").click()
    expect(second).to_contain_text("Urgent")
    expect(notice).to_contain_text("Team leads")
    tree.get_by_role("button", name="Remove trigger 2").click()
    expect(second).to_have_count(0)
    tree.get_by_role("button", name="Remove Notify by role").click()
    expect(notice).to_have_count(0)
    expect(tree.locator("[data-rule-action=team]")).to_be_visible()
    assert not page.console_errors
