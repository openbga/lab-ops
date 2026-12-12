"""The first Lab eVal system, starting with an empty risk scale."""

import secrets

import pytest
from conftest import View
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_register_and_withdraw_a_proposed_version(page: Page, view: View):
    from core.models import LabModule

    page.set_viewport_size({"width": 360 if view.phone else 1280, "height": 800})

    password = secrets.token_urlsafe(20)
    make_user("e2e_lead", password, "supervisor")
    LabModule.objects.create(key="labeval", is_enabled=True)
    sign_in(page, "e2e_lead", password)
    page.goto("/validation/")
    expect(page.get_by_text("No systems yet")).to_be_visible()
    fits(page)
    page.get_by_role("link", name="Add risk level", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    field(dialog, "Name").fill("Local review")
    field(dialog, "Rank").fill("1")
    dialog.get_by_role("button", name="Add risk level").click()
    expect(page.get_by_text("Risk level added.")).to_be_visible()
    page.goto("/validation/")
    page.get_by_role("link", name="New system", exact=True).first.click()
    field(dialog, "System name").fill("Courier label printer")
    pick(field(dialog, "Owner"), label="E2E e2e_lead (e2e_lead)")
    field(dialog, "Version").fill("1.4")
    field(dialog, "Supplier").fill("Packaging team")
    field(dialog, "Intended use").fill("Print parcel labels")
    field(dialog, "Configuration").fill("Small label stock")
    pick(field(dialog, "Risk level"), label="Local review")
    dialog.get_by_role("button", name="Register system").click()
    expect(dialog.get_by_role("alert").first).to_be_visible()
    expect(field(dialog, "Reason for risk level")).to_be_focused()
    field(dialog, "Reason for risk level").fill("Staff check every label")
    expect(field(dialog, "Version")).to_have_value("1.4")
    fits(page)
    dialog.get_by_role("button", name="Register system").click()
    expect(page.get_by_text("System registered.")).to_be_visible()
    expect(page.get_by_text("Print parcel labels", exact=True)).to_be_visible()
    fits(page)
    page.locator("[data-vr-documentation-toggle]").first.click()
    guide = page.locator("#vr-documentation")
    expect(guide).to_contain_text("Check the version in use")
    page.get_by_role("button", name="Close documentation").click()
    expect(guide).to_be_hidden()
    if view.phone:
        page.set_viewport_size({"width": 430, "height": 900})
        fits(page)
    page.get_by_role("link", name="Withdraw version").first.click()
    field(dialog, "Reason").fill("The printer changed.")
    dialog.get_by_role("button", name="Withdraw version").click()
    expect(page.get_by_text("Version withdrawn.")).to_be_visible()
    expect(page.get_by_text("The printer changed.", exact=True)).to_be_visible()
    page.get_by_role("link", name="Add version", exact=True).first.click()
    expect(field(dialog, "Version")).to_have_value("1.4")
    expect(field(dialog, "Version")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.goto("/validation/")
    expect(page.get_by_text("1.4 (withdrawn)")).to_be_visible()
    fits(page)
    assert not page.console_errors
