"""Neighboring user journeys for the second independent My work review."""

import re
from pathlib import Path

import pytest
from helpers import field, native_select, sign_in
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)

WEBSITE = Path(__file__).resolve().parents[1] / "website" / "index.html"
DAYS = "Waiting on the client too long after (days)"


def test_definitions_and_the_two_dashboard_actions_keep_their_own_keyboard_focus(page, demo, view):
    from core.models import DashboardSettings

    sign_in(page, "demo_admin", demo.password)
    page.get_by_role("navigation", name="Dashboards").get_by_text("My work", exact=True).click()
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    trigger = page.get_by_role("button", name="Definitions")
    trigger.press("Enter")
    sheet = page.get_by_role("dialog", name="Definitions")
    expect(sheet).to_be_focused()
    expect(sheet.get_by_role("link", name=re.compile("Dashboard settings"))).to_have_count(0)
    close = sheet.get_by_role("button", name="Close Definitions")
    close.focus()
    for key in ("Tab", "Shift+Tab", "Shift+Tab", "Tab"):
        page.keyboard.press(key)
        assert sheet.evaluate("el => el.contains(document.activeElement)")
    close.press("Enter")
    expect(sheet).to_be_hidden()
    expect(trigger).to_be_focused()

    create = page.get_by_role("link", name="New organization", exact=True)
    expect(create).to_have_count(1)
    if view.phone:
        position = create.bounding_box()
        assert position["y"] >= view.viewport["height"] * 0.75
        assert position["height"] >= 44
    create.press("Enter")
    new_client = page.get_by_role("dialog", name="New client organization")
    expect(field(new_client, "Organization name")).to_be_focused()
    page.keyboard.press("Escape")
    expect(new_client).to_be_hidden()
    expect(create).to_be_focused()

    settings = page.get_by_role("link", name="Dashboard settings", exact=True)
    settings.press("Enter")
    form = page.get_by_role("dialog", name="Dashboard settings")
    days = field(form, DAYS)
    expect(days).to_be_focused()
    days.fill("14")
    page.keyboard.press("Escape")
    confirm = page.get_by_role("dialog", name="Discard unsaved changes?")
    keep = confirm.get_by_role("button", name="Keep editing")
    expect(keep).to_be_focused()
    keep.press("Enter")
    expect(confirm).to_be_hidden()
    expect(days).to_have_value("14")
    form.get_by_role("link", name="Cancel").press("Enter")
    expect(keep).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(confirm.get_by_role("button", name="Discard changes")).to_be_focused()
    page.keyboard.press("Enter")
    expect(form).to_be_hidden()
    expect(settings).to_be_focused()
    assert not DashboardSettings.objects.exists()


def test_partial_module_selections_keep_due_and_definitions_in_agreement(page, demo):
    from accounts.models import User
    from core.models import LabModule
    from core.modules import set_enabled

    admin = User.objects.get(username="demo_admin")
    sign_in(page, "demo_client_services", demo.password)
    work = page.get_by_role("region", name="Your work")
    risk = page.get_by_role("region", name="At risk")
    due = work.get_by_role("link", name=re.compile(r"^Due\b"))

    def open_due_work_types():
        due.click()
        expect(page.get_by_role("heading", level=1, name="Due")).to_be_visible()
        filters = page.get_by_role("search", name="Filter due work")
        return set(native_select(field(filters, "Work type")).locator("option").all_text_contents())

    work_types = {
        "documents": "Document reading",
        "nonconformance": "Nonconformance action",
        "internal_audits": "Finding response",
        "labeval": "Software review",
    }
    module_types = set(work_types.values())
    remaining_types = module_types.copy()
    assert remaining_types <= open_due_work_types()

    # Each switch removes its work type from Due and keeps the dashboard group in place.
    for module, work_type in work_types.items():
        set_enabled(
            actor=admin,
            key=module,
            enabled=False,
            expected_revision=LabModule.objects.get(key=module).revision,
            reason="Review of the demonstration's active work areas.",
        )
        page.goto("/")
        expect(work.get_by_role("heading", level=3)).to_have_text(
            ["Service desk", "Clients", "Dated work"]
        )
        expect(risk.get_by_role("heading", level=3)).to_have_text(["Service desk"])
        labels = page.locator(".vr-dashboard [data-row] strong").all_text_contents()
        urls = page.locator(".vr-dashboard [data-row]").evaluate_all(
            "links => links.map(link => link.href)"
        )
        assert len(urls) == len(set(urls)) == len(labels)
        work.get_by_role("button", name="Definitions").click()
        sheet = page.get_by_role("dialog", name="Definitions")
        expect(sheet.locator("dt")).to_have_text(labels)
        sheet.get_by_role("button", name="Close Definitions").click()
        expect(sheet).to_be_hidden()
        remaining_types.remove(work_type)
        assert open_due_work_types() & module_types == remaining_types

    page.goto("/")
    new_client = page.get_by_role("link", name="New organization", exact=True)
    count = page.locator('[data-row="no-contact"] .vr-queue-count')
    before = int(count.inner_text().split()[0])
    new_client.click()
    form = page.get_by_role("dialog", name="New client organization")
    field(form, "Organization name").fill("Round Two Demonstration Clinic")
    field(form, "Account code").fill("ROUNDTWO")
    form.get_by_role("button", name="Create organization").click()
    expect(
        page.get_by_role("heading", level=1, name="Round Two Demonstration Clinic")
    ).to_be_visible()
    page.goto("/")
    assert int(count.inner_text().split()[0]) == before + 1
    assert page.console_errors == []


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_published_dashboard_hero_loads_in_both_densities_and_describes_its_contents(
    browser, browser_context_args, theme
):
    for scale, width in ((1, 1440), (2, 2880)):
        with browser.new_context(
            **{
                **browser_context_args,
                "viewport": {"width": 1366, "height": 860},
                "color_scheme": theme,
                "device_scale_factor": scale,
            }
        ) as session:
            tab = session.new_page()
            tab.goto(WEBSITE.as_uri())
            hero = tab.locator('img[src$="dashboard-1440.webp"]')
            actual = hero.evaluate("async img => { await img.decode(); return img.currentSrc; }")
            suffix = "-dark" if theme == "dark" else ""
            assert actual.endswith(f"/dashboard{suffix}-{width}.webp")
            alt = hero.get_attribute("alt").casefold()
            # Stable details visible in these checked-in pictures at both densities.
            for detail in (
                "new organization",
                "seven open tickets",
                "one overdue",
                "one ticket is waiting for our answer",
                "two of them at zero",
                "the organizations row says incomplete",
            ):
                assert detail in alt
