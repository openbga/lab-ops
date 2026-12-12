"""A software check, a result and a correction, using synthetic evidence."""

import secrets

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_software_check_and_result_history(page: Page, view: View):
    from labeval.tests.testing_setup import approved

    password = secrets.token_urlsafe(24)
    actor = make_user("schedule_owner", password, "supervisor")
    plan = approved(actor)
    sign_in(page, actor.username, password)
    coverage = reverse("labeval:coverage", args=[plan.version.system_id, plan.version_id, plan.pk])
    page.goto(coverage)
    expect(page.locator("main").get_by_text("Missing test", exact=True)).to_be_visible()
    dialog = page.locator("#vr-form-dialog")
    page.get_by_role("link", name="Add test", exact=True).first.press("Enter")
    field(dialog, "Test name").fill("Print a week")
    pick(field(dialog, "Requirements"), label="Includes weekends")
    field(dialog, "Steps").fill("Export a Monday through Sunday")
    field(dialog, "Reason").fill("Check that all dates appear in print.")
    dialog.get_by_role("button", name="Add test").click()
    expect(field(dialog, "Expected results")).to_be_focused()
    expect(field(dialog, "Steps")).to_have_value("Export a Monday through Sunday")
    field(dialog, "Expected results").fill("Seven columns")
    dialog.get_by_role("button", name="Add test").click()
    expect(page.locator("main").get_by_text("Not run", exact=True)).to_be_visible()
    page.get_by_role("link", name="Record run").first.click()
    expect(dialog.get_by_text("Use synthetic data")).to_be_visible()
    field(dialog, "Actual result").fill("Five columns")
    field(dialog, "Reason").fill("Record the first layout check.")
    pick(field(dialog, "Outcome"), label="Failed")
    dialog.locator("input[type=file]").set_input_files(
        {"name": "export.txt", "mimeType": "text/plain", "buffer": b"5 columns"}
    )
    dialog.get_by_role("button", name="Record run").click()
    expect(page.locator("main").get_by_text("Five columns", exact=True)).to_be_visible()
    expect(page.locator("main").get_by_text("SHA-256", exact=False)).to_be_visible()
    for width in [360, 430] if view.phone else [1280]:
        page.set_viewport_size({"width": width, "height": 850})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(coverage)
    expect(page.locator("main").get_by_text("Open failures", exact=True).first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if not view.phone:
        page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
        help_panel = page.locator("#vr-documentation")
        expect(help_panel).to_be_visible()
        expect(help_panel.locator('[data-vr-documentation-id="labeval-coverage"]')).to_be_visible()
        page.keyboard.press("Escape")
        expect(help_panel).to_be_hidden()
    page.get_by_role("link", name="Print a week", exact=True).click()
    page.get_by_role("link", name="Correct result").click()
    expect(field(dialog, "Actual result")).to_have_value("Five columns")
    field(dialog, "Actual result").fill("Seven columns")
    pick(field(dialog, "Outcome"), label="Passed")
    field(dialog, "Reason for correction").fill("Used the wrong export")
    dialog.get_by_role("button", name="Correct result").click()
    expect(page.locator("main").get_by_text("Used the wrong export", exact=True)).to_be_visible()
    expect(page.locator("main").get_by_text("Five columns", exact=True)).to_be_visible()
    expect(page.locator("main").get_by_text("No open failures", exact=True)).to_be_visible()
    assert not page.console_errors
