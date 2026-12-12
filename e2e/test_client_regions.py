"""Choosing a country refreshes eligible account owners in the organization dialog."""

import pytest
from django.urls import reverse
from helpers import field, pick
from playwright.sync_api import expect

from accounts.models import User
from clients.models import Client
from core.lookups import staff_label
from locations.models import Region, RegionCountry
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db(transaction=True)


def test_account_owner_follows_the_country(page, sign_in_as, view):
    sign_in_as("admin")
    admin = User.objects.get(username="demo_admin")
    manager = User.objects.get(username="demo_account_manager")
    region = Region.objects.create(name="Northern accounts")
    RegionCountry.objects.create(region=region, country="CA")
    RegionGrant.objects.create(user=admin, region=None, granted_by=admin)
    RegionGrant.objects.create(user=manager, region=region, granted_by=admin)
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})

    page.goto(reverse("clients:client-list"))
    page.get_by_role("link", name="New organization", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    owner = field(dialog, "Account owner")
    dialog.locator(".ts-wrapper").get_by_role("combobox", name="Account owner").click()
    expect(page.get_by_role("option", name=staff_label(admin), exact=True)).to_be_visible()
    expect(page.get_by_role("option", name=staff_label(manager), exact=True)).to_have_count(0)
    page.keyboard.press("Escape")
    field(dialog, "Organization name").fill("Example Northern Partner")
    pick(field(dialog, "Country"), "CA")
    pick(owner, label=staff_label(manager))
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", name="Example Northern Partner").first).to_be_visible()
    assert Client.objects.get(name="Example Northern Partner").account_owner == manager
    page.goto(reverse("clients:client-list", query={"region": "none"}))
    expect(page.locator("main")).not_to_contain_text("Example Northern Partner")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("button", name="Help", exact=True).click()
    drawer = page.get_by_role("dialog", name="Page documentation")
    expect(drawer).to_contain_text("No region")
    drawer.get_by_role("button", name="Close documentation").click()
    assert not page.console_errors
