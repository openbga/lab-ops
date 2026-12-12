"""Maintain the saved reason catalog and reuse editable wording in a real change."""

import re

import pytest
from conftest import View, demo_password
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

from core.models import Lab

pytestmark = pytest.mark.django_db(transaction=True)


def test_saved_reasons_can_be_edited_used_and_retired(page: Page, view: View):
    Lab.objects.create(name="Example Reference Laboratory")
    password = demo_password()
    admin = make_user("reason-admin", password, "admin")
    sign_in(page, admin.username, password)
    page.goto("/lab/security/")
    page.get_by_role("link", name="Saved reasons", exact=True).click()
    expect(page.get_by_text("No saved reasons yet", exact=True)).to_be_visible()

    page.get_by_role("link", name="New saved reason", exact=True).first.click()
    add = page.get_by_role("dialog", name="New saved reason")
    original = "Updated the local procedure."
    field(add, "Wording").fill(original)
    add.get_by_role("button", name="Add reason").click()
    expect(add).to_be_hidden()
    expect(page.get_by_text("Saved reason added.", exact=True)).to_be_visible()

    page.get_by_role("link", name=original, exact=True).click()
    edit = page.get_by_role("dialog", name="Edit saved reason")
    revised = "Aligned the settings with the revised procedure."
    field(edit, "Wording").fill(revised)
    save_reason = edit.get_by_role("button", name="Save changes")
    save_reason.click()
    reason = field(edit, "Reason")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(field(edit, "Wording")).to_have_value(revised)
    reason.fill("Use the wording from the signing procedure.")
    save_reason.click()
    expect(edit).to_be_hidden()
    reason_link = page.get_by_role("link", name=revised, exact=True)
    expect(reason_link).to_be_visible()

    security = page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Security settings", exact=True
    )
    security.click()
    signatures = page.get_by_role("region", name="Electronic signatures")
    signing_link = signatures.get_by_role("link", name="Edit signing policy")
    signing_link.click()
    signing = page.get_by_role("dialog", name="Edit signing policy")
    attempts = field(signing, "Failed attempts before a pause")
    previous_limit = attempts.input_value()
    attempts.fill("4" if previous_limit != "4" else "5")
    explanation = field(signing, "Reason")
    detail = "The change applies to the review team."
    explanation.fill(detail)
    pick(field(signing, "Insert a saved reason"), label=revised)
    expect(explanation).to_be_focused()
    expect(explanation).to_have_value(re.compile(re.escape(detail)))
    expect(explanation).to_have_value(re.compile(re.escape(revised)))
    recorded = f"{revised} {detail}"
    explanation.fill(recorded)
    signing.get_by_role("button", name="Save changes").click()
    expect(signing).to_be_hidden()
    expect(page.get_by_text("Signing policy saved.", exact=True)).to_be_visible()

    page.get_by_role("link", name="Saved reasons", exact=True).click()
    reason_link.click()
    edit.get_by_role("checkbox", name="Active", exact=True).uncheck()
    reason.fill("Retire wording for a superseded procedure.")
    save_reason.click()
    expect(edit).to_be_hidden()
    expect(page.get_by_role("row").filter(has=reason_link)).to_contain_text("Inactive")

    security.click()
    signing_link.click()
    expect(explanation).to_be_visible()
    expect(field(signing, "Insert a saved reason")).to_have_count(0)
    manual = "Restore the previous limit after the scheduled review."
    attempts.fill(previous_limit)
    explanation.fill(manual)
    signing.get_by_role("button", name="Save changes").click()
    expect(signing).to_be_hidden()
    signatures.get_by_role("link", name="Record history").click()
    history = page.get_by_role("region", name="History", exact=True)
    expect(history).to_contain_text(recorded)
    expect(history).to_contain_text(manual)
    assert page.console_errors == []
