"""Review an intake decision and record a same-laboratory placement exception."""

import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect

from desk.services import correct_country
from desk.tests.test_contract import new_request
from locations.models import Region
from routing import placement
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_review_and_explain_a_team_change(page, theme):
    password = secrets.token_urlsafe(18)
    admin = make_user("intake-admin", password, "admin")
    Region.objects.create(name="North")
    group = RequestCategory.objects.create(name="Deliveries", key="deliveries")
    category = RequestCategory.objects.create(name="Pickup", key="pickup", parent=group)
    original = Team.objects.create(name="Receiving", slug="receiving")
    replacement = Team.objects.create(name="Dispatch", slug="dispatch")
    placement.save(
        actor=admin,
        definition=placement.Definition("Pickup enquiries", str(original.pk)),
        reason="New intake policy",
    )
    ticket = new_request(admin, category, country="CA")
    correct_country(
        actor=admin, request=ticket, expected_revision=1, country="US", reason="Confirmed address"
    )
    page.emulate_media(color_scheme=theme)
    sign_in(page, admin.username, password)
    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    dialog = page.locator("#vr-form-dialog")
    assign = page.get_by_role("link", name="Assign", exact=True).first
    for width in (1280, 430, 360):
        page.set_viewport_size({"width": width, "height": 844})
        expect(page.locator("main")).to_contain_text("Review placement")
        expect(page.locator("main")).to_contain_text("Receiving · Pickup enquiries (revision 1)")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assign.press("Enter")
        expect(dialog).to_be_visible()
        expect(dialog).to_contain_text("Changing teams records an exception")
        expect(dialog.locator(".ts-wrapper:focus-within")).to_be_visible()
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
        if width != 360:
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()
            expect(assign).to_be_focused()

    dialog.get_by_role("button", name="Help").click()
    drawer = page.locator("#vr-documentation")
    expect(drawer).to_contain_text("override a placement rule")
    drawer.get_by_role("button", name="Close documentation").click()
    pick(field(dialog, "Assign to"), f"{replacement.pk}:")
    submit = dialog.get_by_role("button", name="Assign", exact=True)
    submit.press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    field(dialog, "Reason").fill("Covering the pickup desk")
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.locator("main")).not_to_contain_text("Review placement")
    expect(page.locator(".vr-entries").first).to_contain_text("Exception to Pickup enquiries")
    page.get_by_role("button", name="Help", exact=True).click()
    expect(drawer).to_contain_text("Review placement")
    drawer.get_by_role("button", name="Close documentation").click()
    page.goto(reverse("desk:request-history", args=[ticket.pk]))
    expect(page.locator("main")).to_contain_text("Exception to Pickup enquiries (revision 1)")
    expect(page.locator("main")).to_contain_text("Covering the pickup desk")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="Help", exact=True).click()
    expect(drawer).to_contain_text("Check a placement exception")
    assert not page.console_errors
