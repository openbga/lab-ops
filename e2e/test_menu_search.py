"""Filter the staff menu by the work a destination supports, without searching records."""

import pytest
from conftest import DESKTOP, NARROW
from playwright.sync_api import expect

from core.models import UserPreference

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("viewport", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_menu_search_by_purpose(page, sign_in_as, viewport):
    page.set_viewport_size(viewport)
    sign_in_as("admin")
    nav = page.locator("#vr-nav")
    expect(nav.locator(".vr-menu-search:not([hidden])")).to_be_attached()
    page.keyboard.press("Control+k")
    search = nav.get_by_role("searchbox", name="Search menu")
    expect(search).to_be_focused()
    results = nav.get_by_role("link")
    status = nav.get_by_role("status")
    expect(status).to_be_empty()
    original = results.count()
    assert original > 10

    # The purpose, summary, common tasks and names no other page uses come from its own guide.
    for query, name in [
        ("  SETUP   hours   OPENING ", "Business calendars"),
        ("audit seals", "Security settings"),
        ("second sign in factor", "Security settings"),
        ("first-response times", "Service targets"),
        ("metadata hosts", "Assistant access"),
    ]:
        search.fill(query)
        expect(results).to_have_count(1)
        expect(results).to_have_accessible_name(name)
        expect(nav.locator(".vr-menu-reason")).to_be_visible()
        expect(nav.locator("#vr-nav-clients")).to_be_hidden()
        expect(nav.locator("#vr-nav-setup")).to_be_visible()
        expect(status).to_contain_text("1")
    # A familiar name, or something set up beneath the destination, finds it by name.
    for query, name in [
        ("rule conditions", "Ticket rules"),
        ("SLA", "Service targets"),
        ("webhooks", "External systems"),
        ("passkeys", "Security settings"),
    ]:
        search.fill(query)
        expect(results).to_have_count(1)
        expect(results).to_have_accessible_name(name)
        expect(nav.locator(".vr-menu-reason")).to_have_count(0)
    search.fill("metadata hosts")
    search.press("ArrowDown")
    expect(results).to_be_focused()
    results.press("ArrowUp")
    expect(search).to_be_focused()

    search.fill("quality capa")
    expect(results).to_have_count(2)
    expect(results.first).to_have_attribute("href", "/quality/capas/")
    search.press("Enter")
    expect(results.first).to_be_focused()
    results.first.press("Escape")
    expect(search).to_be_focused()
    expect(results).to_have_count(original)

    search.fill("no-such-destination")
    expect(status).to_contain_text("No matches")
    expect(results).to_have_count(0)
    expect(nav.locator(".vr-nav-heading:visible")).to_have_count(0)
    nav.get_by_role("button", name="Clear text").click()
    expect(search).to_be_focused()
    expect(results).to_have_count(original)
    expect(status).to_be_empty()
    search.fill("ticket category")
    expect(results).to_have_count(1)
    expect(results).to_have_accessible_name("Ticket categories")
    target = results.get_attribute("href")
    search.press("Enter")
    page.wait_for_url("**" + target)
    expect(page.get_by_role("heading", level=1, name="Ticket categories")).to_be_visible()
    assert not page.console_errors


def test_menu_search_respects_access_and_keeps_the_rail_preference(page, sign_in_as):
    page.set_viewport_size(DESKTOP)
    sign_in_as("technical")
    nav = page.locator("#vr-nav")
    search = nav.get_by_role("searchbox", name="Search menu")
    with page.expect_response("**/preferences/"):
        nav.get_by_role("button", name="Collapse menu").click()
    expect(search).to_be_hidden()
    page.keyboard.press("Meta+k")
    expect(search).to_be_focused()
    for query in ("opening hours", "security settings", "audit seals", "setup ticket"):
        search.fill(query)
        expect(nav.get_by_role("link")).to_have_count(0)
    search.press("Escape")
    expect(search).to_have_value("")
    search.press("Escape")
    expect(search).to_be_hidden()
    expect(nav.get_by_role("button", name="Expand menu")).to_be_visible()
    assert (
        UserPreference.objects.get(user__username="demo_technical", key="nav.collapsed").value
        is True
    )
    lookup = page.locator("#vr-lookup-q")
    lookup.fill("keep typing")
    lookup.press("Control+k")
    expect(lookup).to_be_focused()
    expect(lookup).to_have_value("keep typing")
    assert not page.console_errors
