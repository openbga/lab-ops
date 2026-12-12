"""Assigning a controlled document for reading to a laboratory role, in the browser, on the
demonstration laboratory: a supervisor assigns a role and the person holding it is asked to read;
the assignment is removed with a reason; a team and a role together are refused with the input
kept; the form does not scroll sideways on a phone. Synthetic data only."""

import re

import pytest
from conftest import DESKTOP, NARROW
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

# A document with a version in effect, not assigned to the Technical staff role in the seed (and
# whose teams do not include Technical).
NUMBER = "POL-PRIV-001"
ROLE = "Technical staff"
ROLE_LABEL = f"{ROLE} (role)"


def no_sideways_scroll(page: Page, where: str):
    page.wait_for_load_state("networkidle")
    sizes = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert sizes[0] <= sizes[1], f"{where}: page scrolls sideways ({sizes[0]} > {sizes[1]})"


def rows(page: Page):
    return page.locator("table.vr-table tbody tr")


def open_document(page: Page, number: str):
    page.goto("/documents/")
    page.get_by_role("link", name=number, exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(number)


def assigned_table(page: Page):
    panel = page.get_by_role("region", name="Reading", exact=True)
    return panel.get_by_role("table", name="Assigned for reading")


def open_assign_form(page: Page):
    page.get_by_role("link", name="Assign for reading", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    return dialog


def assign_role(page: Page, dialog):
    pick(field(dialog, "Role"), label=ROLE)
    field(dialog, "Reason").fill("Technical staff now need this policy.")
    dialog.get_by_role("button", name="Assign", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(re.compile(r"^Assigned for reading\."))).to_be_visible()
    expect(assigned_table(page).locator("tbody tr").filter(has_text=ROLE_LABEL)).to_have_count(1)


VIEWS = [
    pytest.param((DESKTOP, "light"), id="desktop-light"),
    pytest.param((NARROW, "dark"), id="phone-dark"),
]


def sign_out(page: Page):
    # The account menu sits in the collapsed navigation on a phone: end the session directly.
    page.context.clear_cookies()


@pytest.mark.parametrize("shown", VIEWS)
def test_a_supervisor_assigns_a_role_and_its_holder_is_asked_to_read(page: Page, demo, shown):
    size, theme = shown
    page.set_viewport_size(size)
    page.emulate_media(color_scheme=theme)
    sign_in(page, "demo_technical", demo.password)
    page.goto("/documents/to-read/")
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    expect(rows(page).filter(has_text=NUMBER)).to_have_count(0)
    sign_out(page)

    sign_in(page, "demo_supervisor", demo.password)
    open_document(page, NUMBER)
    assigned = assigned_table(page)
    expect(assigned).not_to_contain_text(ROLE)
    dialog = open_assign_form(page)
    expect(field(dialog, "Role")).to_be_visible()
    assign_role(page, dialog)
    expect(assigned).to_contain_text("Client services")
    assert page.console_errors == []
    sign_out(page)

    sign_in(page, "demo_technical", demo.password)
    page.goto("/documents/to-read/")
    row = rows(page).filter(has_text=NUMBER)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("To read")
    assert page.console_errors == []


@pytest.mark.parametrize("size", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_a_supervisor_removes_a_role_assignment_with_a_reason(page: Page, demo, size):
    page.set_viewport_size(size)
    sign_in(page, "demo_supervisor", demo.password)
    open_document(page, NUMBER)
    assign_role(page, open_assign_form(page))

    assigned = assigned_table(page)
    role_row = assigned.locator("tbody tr").filter(has_text=ROLE_LABEL)
    role_row.get_by_role("link", name=re.compile("^Remove")).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(ROLE)
    # A reason is required.
    dialog.get_by_role("button", name="Remove assignment").click()
    expect(dialog).to_be_visible()
    field(dialog, "Reason").fill("Synthetic: the role no longer needs this policy.")
    dialog.get_by_role("button", name="Remove assignment").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Assignment removed.")).to_be_visible()
    expect(assigned.locator("tbody tr").filter(has_text=ROLE_LABEL)).to_have_count(0)
    expect(assigned).to_contain_text("Client services")
    assert page.console_errors == []


def test_a_team_and_a_role_together_are_refused_with_the_input_kept(page: Page, demo):
    sign_in(page, "demo_supervisor", demo.password)
    open_document(page, NUMBER)
    dialog = open_assign_form(page)
    pick(field(dialog, "Team"), label="Technical")
    pick(field(dialog, "Role"), label=ROLE)
    dialog.get_by_role("button", name="Assign", exact=True).click()
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Choose one of a team, a role or a person.")
    expect(native_select(field(dialog, "Role"))).to_have_value("technical")
    expect(native_select(field(dialog, "Team"))).not_to_have_value("")
    assert page.console_errors == []


def test_the_assign_form_does_not_scroll_sideways_on_a_phone(page: Page, demo):
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="light")
    sign_in(page, "demo_supervisor", demo.password)
    open_document(page, NUMBER)
    href = page.get_by_role("link", name="Assign for reading", exact=True).get_attribute("href")
    dialog = open_assign_form(page)
    expect(field(dialog, "Role")).to_be_visible()
    no_sideways_scroll(page, "assign form with the Role field")
    pick(field(dialog, "Role"), label=ROLE)
    no_sideways_scroll(page, "assign form with a role chosen")
    page.goto(href)  # the form's own address, a full page
    expect(field(page, "Role")).to_be_visible()
    no_sideways_scroll(page, "assign form as a full page")
    assert page.console_errors == []
