"""Switch ticket queues from the context column or the Views menu."""

import re

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from accounts.models import User
from desk.models import SavedView

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_queues_and_views_open_the_same_tickets(page, sign_in_as, scheme):
    page.emulate_media(color_scheme=scheme)
    sign_in_as("admin")
    saved = SavedView.objects.create(
        owner=User.objects.get(username="demo_supervisor"),
        name="No match " + "x" * 71,
        shared_with="everyone",
        filters={"view": "all", "q": "Synthetic missing ticket 824711"},
    )
    page.goto(reverse("desk:request-list"))
    column = page.get_by_role("navigation", name="Queues")
    opener = page.get_by_role("button", name="Views", exact=True)
    menu = page.locator(".vr-view-menu")
    for width in (1366, 1199, 1200, 430, 360):
        page.set_viewport_size({"width": width, "height": 844})
        if width >= 1200:
            expect(opener).to_be_hidden()
            expect(column).to_be_visible()
            picker = column
        else:
            expect(column).to_be_hidden()
            opener.press("Enter")
            expect(menu).to_be_visible()
            picker = menu
        current = picker.locator('[aria-current="page"]')
        expect(current).to_have_count(1)
        expect(current).to_have_text(re.compile(r"^My open\s+\d+$"))
        link = picker.get_by_role("link", name=f"{saved.name} Everyone 0", exact=True)
        link.focus()
        expect(link).to_be_in_viewport()
        if width < 576:
            assert link.bounding_box()["height"] >= 44
        assert picker.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        link.press("Enter")
        expect(page.get_by_role("heading", level=1)).to_have_text(saved.name)
        expect(page.locator(".vr-empty-body")).to_be_visible()
        if width < 1200:
            opener.press("Enter")
        expect(current).to_have_text(f"{saved.name} Everyone 0")
        picker.get_by_role("link", name=re.compile(r"^My open\s")).press("Enter")
        expect(page.get_by_role("heading", level=1)).to_have_text("My open")
    page.get_by_role("button", name="Help", exact=True).click()
    help_drawer = page.get_by_role("dialog", name="Page documentation")
    expect(help_drawer).to_contain_text("Choose another view under Queues")
    assert not page.console_errors
