"""The same address controls work in record dialogs and ordinary forms."""

import pytest
from django.urls import reverse
from helpers import field, pick
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_country_switch_keeps_values_and_submits_only_active_state(page, sign_in_as, view):
    from clients.models import Client

    sign_in_as("admin")
    page.goto(reverse("clients:client-list"))
    page.get_by_role("link", name="New organization", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    pick(field(dialog, "State"), "NY")
    country = field(dialog, "Country")
    pick(country, "CA")
    region = field(dialog, "State, province or region")
    region.fill("Québec")
    field(dialog, "Postal code").fill("H0H 0H0")
    pick(country, "US")
    expect(field(dialog, "State")).to_contain_text("New York")
    expect(field(dialog, "ZIP code")).to_have_value("H0H 0H0")
    pick(country, "CA")
    expect(region).to_have_value("Québec")
    save = dialog.get_by_role("button", name="Create organization", exact=True)
    save.click()
    name = field(dialog, "Organization name")
    expect(name).to_be_focused()
    expect(region).to_have_value("Québec")
    expect(country).to_contain_text("Canada")
    name.fill("Example Northern Organization")
    save.click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Québec H0H 0H0", exact=False).first).to_be_visible()
    organization = Client.objects.get(name="Example Northern Organization")
    assert organization.address_lines == ["Québec H0H 0H0", "Canada"]
    assert not page.console_errors
