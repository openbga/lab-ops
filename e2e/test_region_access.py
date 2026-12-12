"""An administrator covers the last account, turns on region access and ends a grant."""

import secrets
from datetime import timedelta

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

from accounts.grant_ends import later_today
from locations.models import Region
from region_access.models import RegionGrant, region_access_enabled

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]


def test_region_access_setup(page: Page, view):
    password = secrets.token_urlsafe(18)
    admin = make_user("e2e-regional", password, "admin")
    area = Region.objects.create(name="Example coast")
    sign_in(page, admin.username, password)
    page.goto(reverse("region_access:overview"))
    expect(page.get_by_role("button", name="Edit region access")).to_be_disabled()
    warning = page.locator("#missing-staff")
    warning.get_by_role("link", name=admin.username).press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    pick(field(dialog, "Region"), str(area.pk))
    field(dialog, "Reason").fill("Desk coverage.")
    field(dialog, "Your password").fill(password)
    dialog.get_by_role("button", name="Add region grant").click()
    expect(page.get_by_text("Region grant added.", exact=True)).to_be_visible()
    expect(warning).to_have_count(0)
    assert RegionGrant.objects.in_force().get(user=admin).region == area

    page.get_by_role("link", name="Edit region access").press("Enter")
    pick(field(dialog, "Limit staff access by region and performing laboratory"), "on")
    field(dialog, "Reason").fill("Every team is ready.")
    dialog.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Region access setting saved.", exact=True)).to_be_visible()
    assert region_access_enabled()

    actions = page.get_by_role("button", name="Actions", exact=True)
    actions.press("Enter")
    page.get_by_role("link", name="Edit last day").press("Enter")
    day = str(later_today() + timedelta(days=14))
    field(dialog, "Last day").fill(day)
    field(dialog, "Reason").fill("Two weeks of cover.")
    dialog.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Last day changed.", exact=True)).to_be_visible()
    expect(page.locator(".vr-table")).to_contain_text(day)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")

    actions.press("Enter")
    page.get_by_role("link", name="Remove region grant").press("Enter")
    field(dialog, "Reason").fill("Work reassigned.")
    dialog.get_by_role("button", name="Remove region grant").click()
    expect(page.get_by_text("Region grant removed.", exact=True)).to_be_visible()
    expect(warning).to_contain_text(admin.username)
    assert region_access_enabled() and not RegionGrant.objects.current().exists()
    assert not page.console_errors
