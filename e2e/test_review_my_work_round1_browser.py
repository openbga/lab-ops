"""Independent browser checks for My work, its settings and the published demo picture
(review round 1). Adapted to the round's resolutions: the Definitions sheet no longer links to the
settings form (a dialog over a sheet lost the sheet's focus trap), so the keyboard journey closes
the sheet and opens the form from the page's own button; and the quality work is a group for each
module with one row for each of its lists, not one row, which docs/product.md now says."""

import re
from pathlib import Path

import pytest
from helpers import field, sign_in
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)

DAYS = "Waiting on the client too long after (days)"
WEBSITE = Path(__file__).resolve().parents[1] / "website" / "index.html"


def test_keyboard_journey_through_definitions_and_settings(page, demo, view):
    sign_in(page, "demo_admin", demo.password)
    page.get_by_role("link", name="My work", exact=True).click()
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    work = page.get_by_role("region", name="Your work")
    risk = page.get_by_role("region", name="At risk")
    first = work.bounding_box()
    second = risk.bounding_box()
    if view.phone:
        assert second["y"] >= first["y"] + first["height"]
    else:
        assert second["x"] >= first["x"] + first["width"]
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    for link in page.locator("a[data-row]").all():
        rect = link.bounding_box()
        assert rect["x"] >= 0 and rect["x"] + rect["width"] <= view.viewport["width"]
        assert rect["height"] >= 44
    trigger = work.get_by_role("button", name="Definitions")
    trigger.focus()
    page.keyboard.press("Enter")
    sheet = page.get_by_role("dialog", name="Definitions")
    expect(sheet).to_be_focused()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    # The sheet opens no dialog of its own: it holds the keyboard focus until it is closed.
    expect(sheet.get_by_role("link", name=re.compile("Dashboard settings"))).to_have_count(0)
    page.keyboard.press("Tab")
    outside = sheet.evaluate(
        """sheet => {
            const active = document.activeElement;
            if (sheet.contains(active)) return null;
            return [active.tagName, active.id, active.getAttribute("href"),
                    active.getAttribute("aria-label")].filter(Boolean).join(" ");
        }"""
    )
    assert outside is None, f"Tab left the visible Definitions sheet and focused {outside}"
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    expect(trigger).to_be_focused()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    # The settings form opens from the page's own button and returns the focus to it.
    open_settings = page.get_by_role("link", name="Dashboard settings", exact=True)
    open_settings.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Dashboard settings")
    expect(field(dialog, DAYS)).to_be_focused()
    expect(field(dialog, DAYS)).to_have_value("7")
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    dialog.get_by_role("link", name="Cancel", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(open_settings).to_be_focused()
    assert page.console_errors == []


def test_direct_settings_without_javascript_can_cancel_without_saving(
    page, demo, view, browser, browser_context_args
):
    from core.models import DashboardSettings

    sign_in(page, "demo_admin", demo.password)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    with browser.new_context(
        **{
            **browser_context_args,
            "viewport": view.viewport,
            "color_scheme": view.theme,
            "java_script_enabled": False,
            "storage_state": page.context.storage_state(),
        }
    ) as session:
        tab = session.new_page()
        assert tab.goto("/dashboard/settings/").ok
        main = tab.get_by_role("main")
        expect(main.get_by_role("heading", level=1)).to_have_text("Dashboard settings")
        field(main, DAYS).fill("90")
        field(main, "Reason").fill("A trial interval.")
        main.get_by_role("link", name="Cancel").click()
        expect(tab.get_by_role("heading", name="Dashboard", level=1)).to_be_visible()
        assert tab.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert not DashboardSettings.objects.exists()


def test_my_work_shows_one_row_for_each_list_in_a_group_for_each_area(page, demo):
    """The roadmap's "up to seven rows" counted the dated quality work as one group. A row is one
    link to one list, so each module that is on shows a group with a row for each of its lists
    (docs/product.md, "Dashboards"): six desk and client rows for client services, and four more
    in three groups with every module on."""
    sign_in(page, "demo_client_services", demo.password)
    expect(page.get_by_role("region", name="Your work")).to_be_visible()
    groups = {}
    for heading in page.locator(".vr-dashboard h3.vr-dashboard-area").all():
        rows = heading.locator("xpath=following-sibling::ul[1]").locator("a[data-row]")
        groups.setdefault(heading.inner_text().strip().title(), []).extend(
            rows.evaluate_all("links => links.map(link => link.getAttribute('href'))")
        )
    assert {name: len(links) for name, links in groups.items()} == {
        "Service Desk": 5,  # four under Your work and Waiting on the client too long, At risk
        "Clients": 1,
        "Quality": 2,
        "Controlled Documents": 1,
        "Internal Audits": 1,
    }
    links = [link for rows in groups.values() for link in rows]
    assert len(links) == len(set(links)) == 10  # each row opens a list of its own


def test_hero_alternative_text_describes_the_oldest_values_in_the_picture(page, demo):
    sign_in(page, "demo_client_services", demo.password)
    organizations = page.get_by_role("link", name=re.compile("Active organizations without"))
    assert int(organizations.locator(".vr-queue-count").inner_text().split()[0]) > 0
    oldest_shown = organizations.locator("time").count() > 0
    expect(organizations).to_contain_text("Incomplete" if not oldest_shown else "Oldest")
    # Inspect the same image description a visitor to the static site receives.
    page.goto(WEBSITE.as_uri())
    hero = page.locator('img[src$="/dashboard-1440.webp"]')
    alt = hero.get_attribute("alt")
    assert alt
    if not oldest_shown:
        assert "each row gives the age or date of its oldest item" not in alt.casefold(), (
            "The pictured row counts two organizations and says Incomplete without an age or date."
        )


def test_settings_history_shows_total_and_only_twenty_newest_reasons(page, demo):
    from accounts.models import User
    from core.dashboard_settings import save_settings

    admin = User.objects.get(username="demo_admin")
    for revision in range(21):
        save_settings(
            actor=admin,
            waiting_on_client_days=revision + 1,
            expected_revision=revision,
            reason=f"Trial interval number {revision + 1}.",
        )
    sign_in(page, "demo_admin", demo.password)
    page.get_by_role("link", name="Dashboard settings", exact=True).click()
    dialog = page.get_by_role("dialog", name="Dashboard settings")
    history = dialog.locator("details").filter(has_text="Changes to the settings")
    summary = history.locator("summary")
    summary.click()
    assert history.locator("li").count() == 20
    assert history.locator("li > span:last-child").all_text_contents() == [
        f"Trial interval number {i}." for i in range(21, 1, -1)
    ]
    assert summary.inner_text() == "Changes to the settings (21)"
