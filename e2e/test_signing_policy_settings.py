"""Edit the signing policy using the shared dialog and keyboard, on desktop and phones."""

import re

import pytest
from conftest import DESKTOP, demo_password
from django.contrib.auth.models import Group
from helpers import field, sign_in
from playwright.sync_api import Page, expect

from accounts.models import User
from core.models import Lab

pytestmark = pytest.mark.django_db(transaction=True)

OVERFLOW = "() => document.documentElement.scrollWidth - window.innerWidth"


@pytest.mark.confirmation
def test_edit_signing_policy_and_read_change_history(page: Page):
    Lab.objects.create(name="Example Reference Laboratory")
    password = demo_password()
    admin = User.objects.create_user(
        "signing-policy-admin", "signing-policy@example.invalid", password
    )
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    sign_in(page, admin.username, password)
    page.goto("/lab/security/")
    help_panel = page.locator("#vr-documentation")
    close_help = help_panel.get_by_role("button", name="Close documentation")
    page.get_by_role("button", name="Help", exact=True).first.click()
    expect(help_panel.get_by_text("Change the signing policy", exact=True)).to_be_visible()
    close_help.click()

    panel = page.get_by_role("region", name="Electronic signatures")
    edit = panel.get_by_role("link", name="Edit signing policy")
    edit.press("Enter")
    dialog = page.get_by_role("dialog", name="Edit signing policy")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Help").click()
    expect(help_panel.get_by_text("Require an independent signer", exact=True)).to_be_visible()
    close_help.click()

    check = dialog.get_by_role("checkbox", name="Require an authenticator code at signing")
    check.focus()
    page.keyboard.press("Space")
    expect(check).to_be_checked()
    field(dialog, "Failed attempts before a pause").fill("101")
    field(dialog, "Signing pause").fill("40")
    field(dialog, "Reason").fill("Apply the revised laboratory signing procedure.")
    field(dialog, "Your password").fill(password)
    save = dialog.get_by_role("button", name="Save changes", exact=True)
    save.press("Enter")
    expect(field(dialog, "Failed attempts before a pause")).to_be_focused()
    expect(field(dialog, "Signing pause")).to_have_value("40")
    expect(check).to_be_checked()
    expect(field(dialog, "Your password")).to_have_count(0)

    field(dialog, "Failed attempts before a pause").fill("3")
    save.press("Enter")
    expect(page.get_by_text("Signing policy saved.")).to_be_visible()
    expect(page).to_have_url(re.compile(r"/lab/security/$"))
    expect(panel.get_by_role("row", name=re.compile("^Signing pause"))).to_contain_text(
        "40 minutes"
    )
    expect(page.get_by_role("region", name="History", exact=True)).to_contain_text(
        "Apply the revised laboratory signing procedure."
    )

    for width in (360, 430, DESKTOP["width"]):
        for theme in ("light", "dark"):
            page.set_viewport_size({"width": width, "height": 800})
            page.emulate_media(color_scheme=theme)
            page.goto("/lab/security/")
            assert page.evaluate(OVERFLOW) <= 0, (width, theme)
            edit.press("Enter")
            expect(check).to_be_focused()
            assert dialog.evaluate("(node) => node.scrollWidth <= node.clientWidth"), (width, theme)
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()
            expect(edit).to_be_focused()
    assert page.console_errors == []
