"""An administrator checks, publishes, replaces and exports a decision table."""

import secrets

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)
ORIGINAL = b"client_state,set_priority\nNY,high\nPA,normal\n"
INVALID = b"client_state,set_priority\nNY,high\n,normal\n"
REPLACEMENT = b"client_state,set_priority\nNY,urgent\nNJ,high\n"


def choose_csv(scope, content):
    field(scope, "CSV file (UTF-8)").set_input_files(
        {"name": "routing.csv", "mimeType": "text/csv", "buffer": content}
    )


def test_decision_table_full_import_and_export(page: Page, demo, view: View):
    sign_in(page, "demo_admin", demo.password)
    page.goto(reverse("decision_tables:table-list"))
    expect(page.get_by_role("heading", level=1, name="Decision tables")).to_be_visible()
    expect(page.get_by_role("link", name="Pickup teams and priorities")).to_be_visible()

    page.get_by_role("link", name="CSV column reference").click()
    expect(page.get_by_role("heading", level=1, name="CSV column reference")).to_be_visible()
    page.get_by_role("link", name="Set priority").click()
    expect(page.get_by_role("heading", level=1, name="Set priority")).to_be_visible()
    urgent = page.get_by_role("row").filter(has=page.get_by_role("rowheader", name="Urgent"))
    expect(urgent.locator("code")).to_have_text("urgent")
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Decision tables"
    ).click()

    opener = page.locator(".vr-page-actions").get_by_role("link", name="New decision table")
    opener.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="New decision table")
    expect(dialog).to_be_visible()
    expect(field(dialog, "Table name")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()
    page.keyboard.press("Enter")
    expect(dialog).to_be_visible()

    dialog.get_by_role("button", name="Help").click()
    help_panel = page.locator("#vr-documentation")
    expect(
        help_panel.locator('[data-vr-documentation-id="decision-tables-upload"]')
    ).to_be_visible()
    expect(help_panel.get_by_text("Check the CSV", exact=True)).to_be_visible()
    help_panel.get_by_role("button", name="Close documentation").click()

    field(dialog, "Table name").fill("Regional priority")
    choose_csv(dialog, INVALID)
    dialog.get_by_role("button", name="Check file").click()
    expect(dialog.get_by_text("Rows 2 and 3 overlap").first).to_be_visible()
    expect(field(dialog, "Table name")).to_have_value("Regional priority")
    expect(dialog.get_by_role("button", name="Import version")).to_have_count(0)

    choose_csv(dialog, ORIGINAL)
    dialog.get_by_role("button", name="Check file").click()
    expect(dialog.get_by_text("Ready to import")).to_be_visible()
    expect(dialog.get_by_text("Rows in new version")).to_be_visible()
    dialog.get_by_role("button", name="Import version").click()
    expect(field(dialog, "Reason for import")).to_be_focused()
    field(dialog, "Reason for import").fill("First regional priorities")
    dialog.get_by_role("button", name="Import version").click()

    expect(page.get_by_role("heading", level=1, name="Regional priority")).to_be_visible()
    expect(page.get_by_text("First regional priorities")).to_be_visible()
    page.get_by_role("link", name="Import new version").click()
    replacement = page.get_by_role("dialog", name="Import new version")
    choose_csv(replacement, REPLACEMENT)
    replacement.get_by_role("button", name="Check file").click()
    expect(replacement.get_by_role("heading", name="Row changes")).to_be_visible()
    changed = replacement.get_by_role("row").filter(
        has=page.get_by_role("rowheader", name="Changed")
    )
    expect(changed).to_contain_text("High")
    expect(changed).to_contain_text("Urgent")
    if view.phone:
        expect(replacement.locator('[data-vr-label="New result"]').first).to_be_visible()
    field(replacement, "Reason for import").fill("Change priority for New York")
    replacement.get_by_role("button", name="Import version").click()

    expect(page.get_by_text("Change priority for New York")).to_be_visible()
    for link, expected in (("Export version 1 CSV", ORIGINAL), ("Export current CSV", REPLACEMENT)):
        with page.expect_download() as download:
            page.get_by_role("link", name=link).click()
        assert download.value.path().read_bytes().splitlines() == expected.splitlines()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert page.console_errors == []


@pytest.mark.parametrize("width", [360, 430])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_reference_and_import_fit_a_phone(page: Page, demo, width, theme):
    page.set_viewport_size({"width": width, "height": 830})
    page.emulate_media(color_scheme=theme)
    sign_in(page, "demo_admin", demo.password)

    problems = []
    for route, args in (
        ("table-reference", ()),
        ("column-reference", ("set_priority",)),
        ("table-create", ()),
    ):
        page.goto(reverse(f"decision_tables:{route}", args=args))
        check(page, route, problems)

    field(page, "Table name").fill("Regional priority")
    choose_csv(page, ORIGINAL)
    page.get_by_role("button", name="Check file").click()
    expect(page.get_by_text("Ready to import")).to_be_visible()
    check(page, "preview", problems)
    assert not problems, "\n".join(problems)


def test_approval_table_identifies_the_form_and_staff(page: Page, view: View):
    from request_forms.services import create_template
    from taxonomy.services import create_category

    password = secrets.token_urlsafe(18)
    user = make_user("office-manager", password, "admin")
    group = create_category(actor=user, key="office", name="Office")
    category = create_category(actor=user, key="orders", name="Orders", parent=group)
    form = create_template(
        actor=user,
        key="supplies",
        name="Order supplies",
        category=category,
        offered_in_portal=False,
    )
    sign_in(page, user.username, password)
    page.goto(reverse("decision_tables:table-reference"))
    page.get_by_role("link", name="Named approvers").click()
    expect(page.get_by_role("heading", name="Named approvers", level=1)).to_be_visible()
    row = page.get_by_role("row").filter(has_text=user.username)
    expect(row.locator("code")).to_have_text(str(user.pk))
    page.goto(reverse("decision_tables:table-create"))
    field(page, "Table name").fill("Office approvers")
    pick(field(page, "Use for"), label=f"Approval steps · {form.name}")
    choose_csv(page, ORIGINAL)
    page.get_by_role("button", name="Check file").click()
    expect(
        page.get_by_text("Include an approvers or approver_team output column.").first
    ).to_be_visible()
    csv = f"priority,approvers\nhigh,{user.pk}\n".encode()
    choose_csv(page, csv)
    page.get_by_role("button", name="Check file").click()
    expect(page.get_by_text("Ready to import", exact=True)).to_be_visible()
    expect(page.locator("dd").filter(has_text=f"Approval steps · {form.name}")).to_be_visible()
    expect(page.get_by_role("row").filter(has_text=user.username)).to_contain_text(f"ID {user.pk}")
    field(page, "Reason for import").fill("Add office approvals")
    page.get_by_role("button", name="Import version").click()
    expect(page.get_by_role("heading", level=1, name="Office approvers")).to_be_visible()
    expect(page.get_by_text(form.name, exact=True).first).to_be_visible()
    expect(page.get_by_text("Replacing it affects future tickets only.")).to_be_visible()
    with page.expect_download() as download:
        page.get_by_role("link", name="Export current CSV").click()
    assert download.value.path().read_bytes().splitlines() == csv.splitlines()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert page.console_errors == []
