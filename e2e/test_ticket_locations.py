"""Exercise country corrections and transfers on the staff desk at both widths and themes."""

import pytest
from django.urls import reverse
from helpers import field, menu_item, pick
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_correction_and_laboratory_transfer(page, sign_in_as, view):
    from desk.models import ServiceRequest
    from locations.models import PerformingLaboratory, Region, RegionCountry
    from teams.models import Team

    sign_in_as("supervisor")
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country="CA")
    lab = PerformingLaboratory.objects.create(code="NOR", name="Example North")
    target = Team.objects.create(name="North team", slug="north-team", laboratory=lab)
    ticket = ServiceRequest.objects.filter(status="open", country="").first()
    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    dialog = page.locator("#vr-form-dialog")
    menu_item(page, "More", "Correct country").click()
    expect(dialog).to_be_visible()
    pick(field(dialog, "Country"), "CA")
    dialog.get_by_role("button", name="Correct country").click()
    expect(field(dialog, "Reason")).to_be_focused()
    expect(field(dialog, "Country")).to_contain_text("Canada")
    field(dialog, "Reason").fill("Confirmed destination")
    dialog.get_by_role("button", name="Correct country").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("main .vr-facts").first).to_contain_text("Canada")
    page.get_by_role("link", name="Assign", exact=True).first.click()
    pick(field(dialog, "Assign to"), f"{target.pk}:")
    field(dialog, "Reason").fill("Equipment available")
    dialog.get_by_role("button", name="Assign", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.locator(".vr-entries").first).to_contain_text("Example North")
    ticket.refresh_from_db()
    assert ticket.region == region and ticket.laboratory == lab
    page.goto(
        reverse(
            "desk:request-list", query={"view": "all", "group_by": "region", "laboratory": lab.pk}
        )
    )
    table = page.locator('table[data-vr-grid="desk.requests"]')
    expect(table).to_contain_text("Example North")
    expect(table.get_by_role("link", name=ticket.number)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("button", name="Help", exact=True).click()
    drawer = page.get_by_role("dialog", name="Page documentation")
    expect(drawer).to_contain_text("Group by")
    expect(drawer).to_contain_text("Performing laboratory")
    drawer.get_by_role("button", name="Close documentation").click()
    assert not page.console_errors
