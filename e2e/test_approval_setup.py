"""Configure and try an approval in a shared dialog and full-page trial."""

import secrets

import pytest
from conftest import View
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def fit(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_setup_and_try_approvals(page: Page, view: View, sign_in_as):
    from accounts.models import User
    from core.lookups import staff_label
    from request_forms.models import RequestTemplate
    from request_forms.services import create_template

    page.set_viewport_size(
        {"width": (360 if view.theme == "light" else 430) if view.phone else 1280, "height": 880}
    )
    sign_in_as("admin")
    admin = User.objects.get(username="demo_admin")
    template = create_template(
        actor=admin,
        key="supply-check",
        name="Supply check",
        category=RequestTemplate.objects.get(key="pickup").category,
    )
    page.goto(f"/setup/request-forms/{template.pk}/")
    fit(page)
    page.get_by_role("link", name="Add approval step").press("Enter")
    dialog = page.get_by_role("dialog")
    expect(field(dialog, "Name")).to_be_focused()
    dialog.locator("[data-vr-documentation-toggle]").click()
    expect(page.locator("#vr-documentation")).to_contain_text("Ask staff to review")
    page.get_by_role("button", name="Close documentation").click()
    field(dialog, "Name").fill("Office review")
    field(dialog, "What to check").fill("Confirm shipping instructions.")
    pick(field(dialog, "Named staff"), label=staff_label(admin))
    signature = field(dialog, "Require signature")
    expect(signature).not_to_be_checked()
    signature.press("Space")
    expect(signature).to_be_checked()
    dialog.get_by_role("button", name="Add condition").press("Enter")
    expect(field(dialog, "Field")).to_be_focused()
    expect(signature).to_be_checked()
    pick(field(dialog, "Field"), value="priority")
    expect(field(dialog, "Comparison")).to_be_focused()
    pick(field(dialog, "Value"), value="high")
    field(dialog, "Remind every").fill("0")
    dialog.get_by_role("button", name="Add approval step").press("Enter")
    expect(field(dialog, "Remind every")).to_be_focused()
    expect(field(dialog, "Name")).to_have_value("Office review")
    expect(signature).to_be_checked()
    field(dialog, "Remind every").fill("2")
    fit(page)
    dialog.get_by_role("button", name="Add approval step").press("Enter")
    panel = page.get_by_role("region", name="Approval steps")
    expect(panel).to_contain_text("Priority is High")
    expect(panel).to_contain_text("Remind every 2 hours")
    expect(panel).to_contain_text("Signature required")
    fit(page)
    panel.get_by_role("link", name="Try approvals").click()
    pick(field(page, "Priority"), value="normal")
    page.get_by_role("button", name="Try approvals").click()
    results = page.get_by_role("region", name="Approval order")
    expect(results).to_contain_text("Not needed")
    expect(results).not_to_contain_text("Signature required")
    pick(field(page, "Priority"), value="high")
    page.get_by_role("button", name="Try approvals").click()
    expect(results).to_contain_text("Ask first")
    expect(results).to_contain_text("Signature required")
    fit(page)
    edit = results.get_by_role("link", name="Office review")
    edit.click()
    expect(field(dialog, "Name")).to_be_focused()
    # Removing a condition can be the only edit, with no typing or selection.
    dialog.get_by_role("button", name="Remove condition 1").press("Enter")
    expect(dialog).to_contain_text("With no conditions every ticket matches.")
    expect(field(dialog, "Name")).to_be_focused()
    cancel = dialog.get_by_role("link", name="Cancel")
    cancel.press("Enter")
    keep = page.get_by_role("button", name="Keep editing", exact=True)
    expect(keep).to_be_focused()
    keep.press("Enter")
    expect(cancel).to_be_focused()
    expect(dialog).to_contain_text("With no conditions every ticket matches.")
    page.keyboard.press("Escape")
    expect(keep).to_be_focused()
    page.get_by_role("button", name="Discard changes").press("Enter")
    expect(edit).to_be_focused()
    edit.press("Enter")
    expect(field(dialog, "Name")).to_be_focused()
    expect(dialog.locator('select[name="t0_0_value"]')).to_have_value("high")
    pick(field(dialog, "Comparison"), value="in")
    expect(field(dialog, "Value")).to_be_focused()
    pick(field(dialog, "Value"), value="urgent")
    dialog.get_by_role("button", name="Use rule conditions").press("Enter")
    expect(field(dialog, "Match conditions and groups")).to_be_focused()
    expect(dialog.locator('select[name="t0_0_value"]')).to_have_values(["high", "urgent"])
    expect(signature).to_be_checked()
    field(dialog, "Name").fill("Shipping review")
    field(dialog, "Reason for change").fill("Clarify the purpose.")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(panel.get_by_role("link", name="Shipping review")).to_be_visible()
    expect(panel).to_contain_text("Priority is one of High, Urgent")
    assert page.console_errors == []


def test_set_up_client_approval_with_margin(page: Page, view: View, sign_in_as):
    from accounts.models import User
    from request_forms.models import Audience, FieldKind, RequestTemplate
    from request_forms.services import create_field, create_template

    page.set_viewport_size(
        {"width": (360 if view.theme == "light" else 430) if view.phone else 1280, "height": 880}
    )
    sign_in_as("admin")
    admin = User.objects.get(username="demo_admin")
    template = create_template(
        actor=admin,
        key="equipment-pickup",
        name="Equipment pickup",
        category=RequestTemplate.objects.get(key="pickup").category,
    )
    create_field(
        actor=admin,
        template_id=template.pk,
        key="amount",
        label="Pickup amount",
        kind=FieldKind.NUMBER,
        audience=Audience.SHOWN,
        whole_number=False,
    )
    page.goto(f"/setup/request-forms/{template.pk}/")
    page.get_by_role("link", name="Add approval step").press("Enter")
    dialog = page.get_by_role("dialog")
    field(dialog, "Name").fill("Agree to collection")
    field(dialog, "What to check").fill("Confirm the pickup amount.")
    field(dialog, "Client organization").press("Space")
    expect(field(dialog, "Client organization")).to_be_checked()
    pick(field(dialog, "Amount field"), label="Pickup amount")
    field(dialog, "Margin").fill("-0.25")
    dialog.get_by_role("button", name="Add approval step").press("Enter")
    expect(field(dialog, "Margin")).to_be_focused()
    expect(field(dialog, "Margin")).to_have_value("-0.25")
    expect(field(dialog, "Client organization")).to_be_checked()
    field(dialog, "Margin").fill("0")
    signature = field(dialog, "Require signature")
    signature.press("Space")
    dialog.get_by_role("button", name="Add approval step").press("Enter")
    expect(signature).to_be_focused()
    expect(signature).to_be_checked()
    expect(dialog).to_contain_text("Only staff approval steps can require a signature.")
    expect(field(dialog, "Client organization")).to_be_checked()
    expect(field(dialog, "Margin")).to_have_value("0")
    signature.press("Space")
    fit(page)
    dialog.get_by_role("button", name="Add approval step").press("Enter")
    panel = page.get_by_role("region", name="Approval steps")
    expect(panel).to_contain_text("Client organization")
    expect(panel).to_contain_text("Pickup amount")
    expect(panel).to_contain_text("Margin · 0")
    fit(page)
    panel.get_by_role("link", name="Try approvals").click()
    page.get_by_role("button", name="Try approvals").click()
    results = page.get_by_role("region", name="Approval order")
    expect(results).to_contain_text("Ask first")
    expect(results).to_contain_text("Client organization")
    fit(page)
    assert page.console_errors == []


def test_restore_client_approval_with_inactive_amount(page: Page):
    from approvals.models import Step
    from request_forms.models import FieldKind, RequestTemplate
    from taxonomy.models import RequestCategory

    password = secrets.token_urlsafe(18)
    admin = make_user("reviewer", password, "admin")
    group = RequestCategory.objects.create(key="service", name="Service")
    category = RequestCategory.objects.create(parent=group, key="supply", name="Supply")
    template = RequestTemplate.objects.create(key="orders", name="Orders", category=category)
    amount = template.fields.create(
        key="count", label="Box count", kind=FieldKind.NUMBER, is_active=False
    )
    step = Step.objects.create(
        template=template,
        key="review",
        name="Order review",
        instructions="Check the order.",
        position=1,
        active=False,
        client_approval=True,
        amount_field=amount,
    )
    sign_in(page, admin.username, password)
    page.goto(f"/approvals/steps/{step.pk}/edit/")
    dialog = page.get_by_role("dialog")
    field(dialog, "Active").press("Space")
    field(dialog, "Reason for change").fill("Resume reviews.")
    dialog.get_by_role("button", name="Use rule conditions").press("Enter")
    expect(field(dialog, "Match conditions and groups")).to_be_focused()
    save = dialog.get_by_role("button", name="Save changes")
    save.press("Enter")
    amount_field = field(dialog, "Amount field")
    expect(amount_field).to_be_focused()
    expect(dialog.locator("select[name=amount_field]")).to_have_value("unavailable")
    expect(field(dialog, "Active")).to_be_checked()
    expect(field(dialog, "Reason for change")).to_have_value("Resume reviews.")
    pick(amount_field, label="No amount")
    save.press("Enter")
    expect(page.get_by_role("link", name="Order review")).to_be_visible()
    step.refresh_from_db()
    assert step.active and step.client_approval and step.amount_field is None
    assert not page.console_errors


def test_try_approvals_with_a_large_catalog_answer(page: Page):
    from approvals.setup import save_step
    from request_forms.models import Catalog, CatalogItem, FieldKind, RequestTemplate
    from taxonomy.models import RequestCategory

    password = secrets.token_urlsafe(18)
    admin = make_user("kit-reviewer", password, "admin")
    group = RequestCategory.objects.create(key="service", name="Service")
    category = RequestCategory.objects.create(parent=group, key="supply", name="Supply")
    template = RequestTemplate.objects.create(key="orders", name="Orders", category=category)
    catalog = Catalog.objects.create(key="trial-kits", name="Trial kits")
    items = CatalogItem.objects.bulk_create(
        [CatalogItem(catalog=catalog, name=f"Kit {i:04}") for i in range(1000)]
    )
    answer = template.fields.create(key="kits", label="Kits", kind=FieldKind.ITEMS, catalog=catalog)
    key = f"answer.{answer.pk}"
    ids = [str(item.pk) for item in items]
    save_step(
        actor=admin,
        template_id=template.pk,
        expected_revision=template.revision,
        key="kit-review",
        name="Kit review",
        instructions="Check kit orders.",
        position=1,
        people=[admin],
        conditions={"all": [{"field": key, "op": "eq", "value": ids[0]}]},
    )
    sign_in(page, admin.username, password)
    page.goto(f"/approvals/forms/{template.pk}/try/")
    kits = page.locator(f'select.tomselected[name="{key}"]')
    # One field per item plus the form controls would exceed Django's 1,000-field limit.
    kits.evaluate("(el, ids) => el.tomselect.setValue(ids)", ids)
    page.get_by_role("button", name="Try approvals").press("Enter")
    expect(page.get_by_role("region", name="Approval order")).to_contain_text("Ask first")
    expect(kits).to_have_values(ids)
    assert not page.console_errors


def test_unavailable_approval_choices_fit_a_right_to_left_dialog(page: Page):
    from approvals.setup import save_step
    from core import preferences
    from core.models import UserPreference
    from request_forms.models import FieldKind, RequestTemplate
    from request_forms.services import update_field
    from taxonomy.models import RequestCategory

    password = secrets.token_urlsafe(18)
    admin = make_user("supply-reviewer", password, "admin")
    UserPreference.objects.create(user=admin, key=preferences.LANGUAGE_KEY, value="ar")
    group = RequestCategory.objects.create(key="service", name="Service")
    category = RequestCategory.objects.create(parent=group, key="supply", name="Supply")
    template = RequestTemplate.objects.create(key="orders", name="Orders", category=category)
    answer = template.fields.create(
        key="size", label="Size", kind=FieldKind.CHOICE, choices=["Small", "Medium", "Large"]
    )
    step = save_step(
        actor=admin,
        template_id=template.pk,
        expected_revision=template.revision,
        key="review",
        name="Review orders",
        instructions="Check the order.",
        position=1,
        people=[admin],
        conditions={
            "all": [{"field": f"answer.{answer.pk}", "op": "in", "value": ["Medium", "Large"]}]
        },
    )
    update_field(
        actor=admin,
        field_id=answer.pk,
        expected_revision=answer.revision,
        choices=["Small", "Medium"],
        reason="Retire the largest size.",
    )
    sign_in(page, admin.username, password)
    page.goto(f"/approvals/steps/{step.pk}/edit/")
    expect(page.locator("html")).to_have_attribute("dir", "rtl")
    dialog = page.get_by_role("dialog")
    expect(dialog.locator("input[name=name]")).to_be_focused()
    expect(dialog.locator("select[name=t0_0_value]")).to_have_values(["Medium"])
    for width in (1280, 360, 430):
        page.set_viewport_size({"width": width, "height": 840})
        assert dialog.locator("#vr-form-content").evaluate("el => el.scrollWidth <= el.clientWidth")
    confirm = dialog.locator("input[name=t0_0_confirm]")
    confirm.focus()
    expect(confirm).to_be_in_viewport()
    assert not page.console_errors


def test_edit_step_with_large_staff_list(page: Page):
    from django.contrib.auth.models import Group

    from accounts.models import User
    from approvals.setup import save_step
    from request_forms.models import RequestTemplate
    from taxonomy.models import RequestCategory

    password = secrets.token_urlsafe(18)
    admin = make_user("editor", password, "admin")
    group = RequestCategory.objects.create(key="service", name="Service")
    category = RequestCategory.objects.create(parent=group, key="supply", name="Supply")
    template = RequestTemplate.objects.create(key="orders", name="Orders", category=category)
    # One field per named approver would exhaust the 1,000-field request limit.
    people = User.objects.bulk_create(
        [User(username=f"staff{i:04}", email=f"staff{i}@example.invalid") for i in range(1001)]
    )
    Group.objects.get_or_create(name="technical")[0].user_set.add(*people)
    step = save_step(
        actor=admin,
        template_id=template.pk,
        expected_revision=template.revision,
        key="review",
        name="Office review",
        instructions="Check the shipping address.",
        position=1,
        people=people,
    )
    sign_in(page, admin.username, password)
    page.goto(f"/approvals/steps/{step.pk}/edit/")
    dialog = page.get_by_role("dialog")
    field(dialog, "Name").fill("Order review")
    field(dialog, "Reason for change").fill("Clarify the name.")
    dialog.get_by_role("button", name="Use rule conditions").press("Enter")
    expect(field(dialog, "Match conditions and groups")).to_be_focused()
    expect(dialog.locator("select[name=people] option:checked")).to_have_count(len(people))
    # A server from before the upgrade must see an invalid ID, not an empty list.
    values = dialog.locator("form").evaluate("form => new FormData(form).getAll('people')")
    assert len(values) == 1 and values[0].startswith("[")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(page.get_by_role("link", name="Order review")).to_be_visible()
    assert set(step.people.values_list("pk", flat=True)) == {person.pk for person in people}
    assert not page.console_errors


def test_rename_cannot_silently_drop_approvers(page: Page):
    from approvals.setup import save_step
    from request_forms.models import RequestTemplate
    from taxonomy.models import RequestCategory
    from teams.models import Team, TeamMembership

    password = secrets.token_urlsafe(18)
    admin = make_user("desk", password, "admin")
    agent = make_user("reviewer", password, "technical")
    team = Team.objects.create(slug="dispatch", name="Dispatch")
    TeamMembership.objects.create(user=agent, team=team)
    group = RequestCategory.objects.create(key="service", name="Service")
    category = RequestCategory.objects.create(parent=group, key="supply", name="Supply")
    template = RequestTemplate.objects.create(key="orders", name="Orders", category=category)
    step = save_step(
        actor=admin,
        template_id=template.pk,
        expected_revision=template.revision,
        key="review",
        name="Office review",
        instructions="Check the shipping address.",
        position=1,
        people=[admin, agent],
        team=team,
    )
    agent.is_active = False
    agent.save(update_fields=["is_active"])
    sign_in(page, admin.username, password)
    page.goto(f"/approvals/steps/{step.pk}/edit/")
    dialog = page.get_by_role("dialog")
    field(dialog, "Name").fill("Order review")
    field(dialog, "Reason for change").fill("Clarify the name.")
    dialog.get_by_role("button", name="Use rule conditions").press("Enter")
    expect(field(dialog, "Match conditions and groups")).to_be_focused()
    save = dialog.get_by_role("button", name="Save changes")
    save.press("Enter")
    staff = field(dialog, "Named staff")
    expect(staff).to_be_focused()
    expect(dialog.locator("select[name=people]")).to_have_values([str(admin.pk), "unavailable"])
    staff.press("Backspace")
    save.press("Enter")
    expect(field(dialog, "Team")).to_be_focused()
    expect(field(dialog, "Name")).to_have_value("Order review")
    expect(dialog.locator("select[name=team]")).to_have_value("unavailable")
    pick(field(dialog, "Team"), label="No team")
    field(dialog, "Reason for change").fill("Rename and remove former approvers.")
    save.press("Enter")
    expect(page.get_by_role("link", name="Order review")).to_be_visible()
    step.refresh_from_db()
    assert step.people.get() == admin and step.team is None
    assert not page.console_errors


def test_restore_approval_step_with_inactive_calendar(page: Page):
    from approvals.models import Step
    from request_forms.models import RequestTemplate
    from service_levels.models import BusinessCalendar
    from taxonomy.models import RequestCategory

    password = secrets.token_urlsafe(18)
    admin = make_user("reviewer", password, "admin")
    group = RequestCategory.objects.create(key="service", name="Service")
    category = RequestCategory.objects.create(parent=group, key="supply", name="Supply")
    template = RequestTemplate.objects.create(key="orders", name="Orders", category=category)
    calendar = BusinessCalendar.objects.create(
        name="Office", hours={"mon": [["09:00", "17:00"]]}, is_active=False
    )
    step = Step.objects.create(
        template=template,
        key="review",
        name="Order review",
        instructions="Confirm the shipping address.",
        position=1,
        active=False,
        target_hours=8,
        calendar=calendar,
    )
    step.people.add(admin)
    sign_in(page, admin.username, password)
    page.goto(f"/approvals/steps/{step.pk}/edit/")
    dialog = page.get_by_role("dialog")
    field(dialog, "Active").press("Space")
    field(dialog, "Reason for change").fill("Resume reviews.")
    dialog.get_by_role("button", name="Use rule conditions").press("Enter")
    expect(field(dialog, "Match conditions and groups")).to_be_focused()
    save = dialog.get_by_role("button", name="Save changes")
    save.press("Enter")
    calendar_field = field(dialog, "Business calendar")
    expect(calendar_field).to_be_focused()
    expect(dialog.locator("select[name=calendar]")).to_have_value("unavailable")
    expect(field(dialog, "Active")).to_be_checked()
    expect(field(dialog, "Reason for change")).to_have_value("Resume reviews.")
    pick(calendar_field, label="Around the clock")
    save.press("Enter")
    expect(page.get_by_role("link", name="Order review")).to_be_visible()
    step.refresh_from_db()
    assert step.active and step.target_hours == 8 and step.calendar is None
    assert not page.console_errors
