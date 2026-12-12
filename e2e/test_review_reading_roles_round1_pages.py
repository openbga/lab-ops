"""Browser regressions for role-based reading on a synthetic laboratory."""

import re

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from helpers import field, make_user, native_select, pick, sign_in
from playwright.sync_api import expect
from signing_helpers import fill_signature

from accounts.models import User
from documents import reading, services
from documents.models import Document

pytestmark = pytest.mark.django_db(transaction=True)


def check_width_and_theme(page, view):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    width = page.evaluate("document.documentElement.scrollWidth")
    assert width <= view.viewport["width"]


def test_manage_role_when_team_has_the_same_name(page, demo, view):
    document = Document.objects.get(number="POL-PRIV-001")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("documents:detail", args=[document.pk]))
    table = page.get_by_role("table", name="Assigned for reading")
    team_row = table.get_by_role("row").filter(has_text="Client services (team)")
    expect(team_row).to_be_visible()
    check_width_and_theme(page, view)

    assign = page.get_by_role("link", name="Assign for reading", exact=True)
    page.goto(assign.get_attribute("href"))
    role = field(page, "Role")
    expect(role).to_be_visible()
    assert native_select(role).locator("option").all_text_contents() == [
        "No role",
        "Administrator",
        "Supervisor",
        "Client services",
        "Account manager",
        "Technical staff",
    ]
    pick(role, label="Client services")
    check_width_and_theme(page, view)
    field(page, "Reason").fill("This role works with the documented procedure.")
    page.get_by_role("button", name="Assign", exact=True).click()
    role_row = table.get_by_role("row").filter(has_text="Client services (role)")
    expect(role_row).to_be_visible()
    expect(team_row).to_be_visible()
    heads = table.get_by_role("rowheader").all_inner_texts()
    assert heads.index("Client services (team)") < heads.index("Client services (role)")

    remove = role_row.get_by_role("link", name=re.compile("Remove"))
    remove_url = remove.get_attribute("href")
    remove.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Client services (role)")
    check_width_and_theme(page, view)
    dialog.get_by_role("link", name="Cancel").click()
    expect(dialog).to_be_hidden()
    expect(remove).to_be_focused()

    page.goto(remove_url)
    expect(field(page, "Reason")).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text("Client services (role)")
    check_width_and_theme(page, view)
    field(page, "Reason").fill("Synthetic review of the role assignment.")
    page.get_by_role("button", name="Remove assignment", exact=True).click()
    expect(role_row).to_have_count(0)
    expect(team_row).to_be_visible()
    assert page.console_errors == []


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_assign_a_role_using_the_native_form_without_script(page, demo):
    document = Document.objects.get(number="POL-PRIV-001")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("documents:detail", args=[document.pk]))
    page.get_by_role("link", name="Assign for reading", exact=True).click()
    page.get_by_label("Role", exact=True).select_option(label="Technical staff")
    field(page, "Reason").fill("This role works with the documented procedure.")
    page.get_by_role("button", name="Assign", exact=True).click()
    table = page.get_by_role("table", name="Assigned for reading")
    expect(table.get_by_role("row").filter(has_text="Technical staff (role)")).to_be_visible()


@pytest.mark.parametrize("surface", ["to-read", "version-reading"])
def test_empty_reading_guidance_includes_role_assignments(page, demo, surface):
    if surface == "to-read":
        reader = make_user("round1_reader", demo.password, "technical")
        sign_in(page, reader.username, demo.password)
        page.goto(reverse("documents:to-read"))
        title = "Nothing to read"
    else:
        sign_in(page, "demo_supervisor", demo.password)
        manual = Document.objects.get(number="EXT-ANA-002")
        version = manual.versions.get()
        page.goto(reverse("documents:version-reading", args=[manual.pk, version.pk]))
        title = "Nobody asked"
    empty = page.locator(".vr-empty").filter(has_text=title)
    expect(empty).to_be_visible()
    guidance = empty.locator(".vr-empty-body").inner_text()
    assert "role" in guidance.casefold(), guidance


@pytest.fixture
def late_reader(demo):
    reader = make_user("round1_late_reader", demo.password, "account_manager")
    manager = User.objects.get(username="demo_supervisor")
    document = Document.objects.get(number="POL-PRIV-001")
    version = services.in_effect_version(document, services.laboratory_today())
    reading.assign(
        actor=manager,
        document=document,
        role="technical",
        expected_revision=document.revision,
        reason="The assignee uses this document in their work.",
    )
    reader.groups.add(Group.objects.get(name="technical"))
    assert version.effective_from < services.laboratory_today()
    return reader, manager, document, version


def test_role_holder_can_read_and_supervisor_can_follow_up(page, demo, view, late_reader):
    reader, manager, document, version = late_reader
    sign_in(page, reader.username, demo.password)
    page.goto(reverse("documents:to-read"))
    number = page.get_by_role("link", name=document.number, exact=True)
    expect(number).to_be_visible()
    check_width_and_theme(page, view)
    number.click()
    dialog = page.locator("#vr-form-dialog")
    expect(field(dialog, "Your password")).to_be_visible()
    check_width_and_theme(page, view)
    field(dialog, "Reason").fill("Read the current instructions before using them.")
    fill_signature(dialog, reader.username, demo.password)
    dialog.get_by_role("button", name="Sign acknowledgement").click()
    expect(dialog).to_be_hidden()
    expect(number).to_have_count(0)

    page.context.clear_cookies()
    sign_in(page, manager.username, demo.password)
    page.goto(reverse("documents:version-reading", args=[document.pk, version.pk]))
    row = page.get_by_role("row").filter(has_text=reader.get_full_name())
    expect(row).to_contain_text("Acknowledged")
    check_width_and_theme(page, view)
    assert page.console_errors == []


@pytest.mark.parametrize(
    ("surface", "section", "label"),
    [
        ("to-read", "Search and views", "Show"),
        ("to-read", "Columns", "Asked from"),
        ("version-reading", "People asked", "Asked from"),
    ],
)
def test_field_help_explains_a_request_created_by_a_role_grant(
    page, demo, surface, section, label, late_reader
):
    reader, manager, document, version = late_reader
    if surface == "to-read":
        sign_in(page, reader.username, demo.password)
        page.goto(reverse("documents:to-read"))
        row = page.get_by_role("row").filter(has_text=document.number)
    else:
        sign_in(page, manager.username, demo.password)
        page.goto(reverse("documents:version-reading", args=[document.pk, version.pk]))
        row = page.get_by_role("row").filter(has_text=reader.get_full_name())
    expect(row).to_contain_text(services.laboratory_today().isoformat())
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    panel = page.locator("#vr-documentation")
    heading = page.locator("summary > span:first-child").filter(has_text=re.compile(f"^{section}$"))
    details = panel.locator("details").filter(has=heading)
    details.locator("summary").click()
    term = details.locator("dt").filter(has_text=re.compile(f"^{label}$"))
    description = term.locator("xpath=following-sibling::dd[1]")
    expect(description).to_be_visible()
    guidance = description.inner_text()
    assert "role" in guidance.casefold(), guidance
