"""Placement setup, a sample ticket and a CSV preview at desk and phone widths."""

import pytest
from conftest import View
from helpers import field, pick
from playwright.sync_api import Page, expect
from test_phone_layout import check, open_filter_sheet

pytestmark = pytest.mark.django_db(transaction=True)


def test_manage_placement(page: Page, view: View, sign_in_as):
    from locations.models import Region, RegionCountry
    from routing.models import Rule, RuleRun
    from taxonomy.models import RequestCategory
    from teams.models import Team

    width = (360 if view.theme == "light" else 430) if view.phone else 1280
    page.set_viewport_size({"width": width, "height": 850})
    issues = []

    def fit(label):
        if view.phone:
            check(page, label, issues)
        else:
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=f".local/placement-{width}-{view.theme}-{label}.png")

    region = Region.objects.create(name="North")
    RegionCountry.objects.create(country="CA", region=region)
    team = Team.objects.create(name="Northern intake", slug="north-intake")
    group = RequestCategory.objects.create(key="regional-ops", name="Regional operations")
    category = RequestCategory.objects.create(parent=group, name="Returns", key="regional-returns")
    sign_in_as("admin")
    page.goto("/setup/rules/")
    page.get_by_role("link", name="Placement rules", exact=True).first.click()
    page.get_by_role("link", name="New placement rule").first.press("Enter")
    dialog = page.get_by_role("dialog")
    name = field(dialog, "Name")
    expect(name).to_be_focused()
    dialog.locator("[data-vr-documentation-toggle]").click()
    expect(page.locator("#vr-documentation")).to_contain_text("Send an exception")
    page.get_by_role("button", name="Close documentation").click()
    name.fill("Regional intake")
    pick(field(dialog, "Team and laboratory"), str(team.pk))
    pick(field(dialog, "Country or region"), f"region:{region.pk}")
    fit("form")
    dialog.get_by_role("button", name="Create placement rule").press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    expect(name).to_have_value("Regional intake")
    field(dialog, "Reason").fill("Schedule regional team")
    dialog.get_by_role("button", name="Create placement rule").click()
    regional = page.get_by_role("row").filter(has_text="Regional intake")
    expect(regional).to_contain_text("Northern intake")
    page.get_by_role("link", name="Try placement").click()
    pick(field(page, "Category"), str(category.pk))
    pick(field(page, "Country"), "CA")
    page.get_by_role("button", name="Try placement").click()
    result = page.get_by_role("region", name="Placement result")
    expect(result).to_contain_text("Northern intake")
    expect(result).to_contain_text("Regional intake")
    fit("trial")
    assert not RuleRun.objects.filter(rule__placement=True).exists()
    page.get_by_role("link", name="Cancel", exact=True).click()
    page.get_by_role("link", name="Import placement rules").press("Enter")
    dialog.get_by_text("CSV codes", exact=True).click()
    expect(dialog.get_by_text("north-intake", exact=True)).to_be_visible()
    fit("codes")
    dialog.get_by_text("CSV codes", exact=True).click()
    field(dialog, "CSV file (UTF-8)").set_input_files(
        {
            "name": "placements.csv",
            "mimeType": "text/csv",
            "buffer": b"name,team,country\nCanadian returns,north-intake,CA\n",
        }
    )
    dialog.get_by_role("button", name="Check file").click()
    expect(dialog.get_by_text("Canadian returns", exact=True)).to_be_visible()
    fit("preview")
    assert Rule.objects.filter(placement=True).count() == 1
    field(dialog, "Reason for import").fill("New exception")
    dialog.get_by_role("button", name="Import placement rules").press("Enter")
    expect(regional).to_contain_text("Earlier rules cover every matching ticket")
    fit("list")
    page.locator("[data-vr-documentation-toggle]").first.click()
    panel = page.locator("#vr-documentation")
    expect(panel).to_contain_text("Find rules that cannot place a ticket")
    fit("help")
    panel.get_by_role("button", name="Close documentation").click()
    if view.phone:
        sheet = open_filter_sheet(page)
        expect(sheet.get_by_role("button", name="Apply", exact=True)).to_be_visible()
        page.keyboard.press("Escape")
        expect(sheet).to_be_hidden()
    regional.get_by_role("button", name="Actions").click()
    regional.get_by_role("link", name="Edit placement rule").click()
    name.fill("Regional review")
    field(dialog, "Reason").fill("Review coverage")
    dialog.get_by_role("button", name="Save changes").click()
    regional = page.get_by_role("row").filter(has_text="Regional review")
    regional.get_by_role("button", name="Actions").click()
    regional.get_by_role("link", name="Retire placement rule").click()
    field(dialog, "Reason").fill("Covered by country rules")
    dialog.get_by_role("button", name="Retire placement rule").click()
    expect(regional).to_contain_text("Retired")
    assert not issues, "\n".join(issues)
    assert not page.console_errors
