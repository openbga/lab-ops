"""Team access setting and the shared form dialog in light and dark, on phone and desktop."""

from pathlib import Path

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from helpers import contrast_failures, field, pick, theme_samples
from playwright.sync_api import Page, expect

from accounts.models import User
from teams import access

pytestmark = pytest.mark.django_db(transaction=True)


def test_team_setting_dialog_and_history(page: Page, view, request, client, settings, live_server):
    admin = User.objects.create_user(
        username="taylor-lab-admin",
        email="taylor-moss@example.invalid",
        first_name="Taylor",
        last_name="Moss",
    )
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_login(admin)
    session = client.cookies[settings.SESSION_COOKIE_NAME]
    page.context.add_cookies(
        [{"name": session.key, "value": session.value, "url": live_server.url}]
    )
    page.goto(reverse("teams:access-overview"))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    failures = contrast_failures(theme_samples(page))
    assert not failures, failures
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Team access")
    expect(page.locator(".vr-page-meta").get_by_text("Off", exact=True)).to_be_visible()
    expect(page.get_by_text("No changes recorded", exact=True)).to_be_visible()

    trigger = page.get_by_role("link", name="Edit team access")
    trigger.press("Enter")
    dialog = page.get_by_role("dialog", name="Edit team access")
    expect(dialog).to_be_visible()
    setting = field(dialog, "Limit staff access by team")
    expect(setting).to_be_focused()
    failures = contrast_failures(theme_samples(page))
    assert not failures, failures
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    expect(trigger).to_be_focused()

    trigger.press("Enter")
    pick(setting, label="On")
    reason = field(dialog, "Reason")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    reason.fill("Receiving and testing now handle separate queues.")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(dialog).not_to_be_visible()
    assert access.policy().is_enabled
    expect(page.locator(".vr-page-meta").get_by_text("On", exact=True)).to_be_visible()
    expect(page.get_by_text("Receiving and testing now handle separate queues.")).to_be_visible()
    expect(page.locator(".vr-timeline").get_by_text("Taylor Moss")).to_be_visible()

    target = request.config.getoption("--screenshots-dir")
    if target:
        out = Path(target)
        out.mkdir(parents=True, exist_ok=True)
        suffix = f"{view.theme}-{'phone' if view.phone else 'desktop'}.png"
        page.screenshot(path=out / f"team-access-{suffix}", full_page=True)
        trigger.press("Enter")
        expect(setting).to_be_focused()
        page.screenshot(path=out / f"team-access-form-{suffix}")
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()

    page.locator("[data-vr-documentation-toggle]").first.click()
    expect(page.locator("#vr-documentation")).to_contain_text("Restricted tickets")
    page.get_by_role("button", name="Close documentation", exact=True).press("Enter")
    for width in (360, 430) if view.phone else (1280,):
        page.set_viewport_size({"width": width, "height": 860})
        expect(trigger).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        if view.phone:
            assert trigger.bounding_box()["height"] >= 44
        trigger.press("Enter")
        expect(setting).to_be_focused()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
    assert not page.console_errors
