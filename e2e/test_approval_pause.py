"""Choose a resolution pause independently from the ticket's other clocks."""

import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, sign_in
from playwright.sync_api import Page, expect

from service_levels.models import ServiceTarget

pytestmark = pytest.mark.django_db(transaction=True)


def test_approval_pause_setup(page: Page):
    password = secrets.token_urlsafe(18)
    admin = make_user("target-manager", password, "admin")
    sign_in(page, admin.username, password)
    page.goto(reverse("service_levels:target-list"))
    dialog = page.get_by_role("dialog")
    page.get_by_role("link", name="New service target").first.press("Enter")
    field(dialog, "Target name").fill("Desk policy")
    field(dialog, "Resolution time").fill("6")
    pause = dialog.get_by_role("checkbox", name="Pause while waiting for approval")
    expect(pause).not_to_be_checked()
    pause.press("Space")
    dialog.get_by_role("button", name="Create target").press("Enter")
    link = page.get_by_role("link", name="Desk policy", exact=True)
    expect(link).to_be_visible()
    saved = ServiceTarget.objects.get()
    assert saved.pause_on_approval and not saved.pause_on_third_party
    for width in (360, 430, 1280):
        page.set_viewport_size({"width": width, "height": 840})
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            expect(page.get_by_text("pauses for approval", exact=True)).to_be_visible()
            link.press("Enter")
            expect(pause).to_be_checked()
            expect(dialog).to_contain_text("Only the resolution clock pauses")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            dialog.get_by_role("button", name="Close form").press("Enter")
            expect(link).to_be_focused()
    page.locator("[data-vr-documentation-toggle]").first.click()
    expect(page.locator("#vr-documentation")).to_contain_text("pauses for approval")
    assert not page.console_errors
