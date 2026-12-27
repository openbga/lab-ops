"""Switch ticket queues from the context column or the Views menu."""

import re
import secrets
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import contrast_failures, make_user, sign_in, theme_samples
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
    queues = page.get_by_role("navigation", name="Queues", exact=True)
    column = page.locator("#vr-context")
    opener = queues.get_by_role("button", name="Views", exact=True)
    menu = queues.locator(".vr-view-menu")
    current = queues.locator('[aria-current="page"]')
    for width in (1366, 1199, 1200, 430, 360):
        page.set_viewport_size({"width": width, "height": 844})
        expect(queues).to_be_visible()
        if width >= 1200:
            expect(opener).to_be_hidden()
            expect(column).to_be_visible()
            expect(column).to_have_css("position", "sticky")
            picker = column
        else:
            expect(column).to_be_hidden()
            expect(opener).to_be_visible()
            expect(opener).to_have_attribute("aria-expanded", "false")
            expect(menu).to_be_hidden()
            expect(queues.get_by_role("link")).to_have_count(0)
            opener.press("Enter")
            expect(opener).to_have_attribute("aria-expanded", "true")
            expect(menu).to_be_visible()
            picker = menu
        samples = theme_samples(page)
        assert "context count" in samples["pairs"]
        assert not contrast_failures(samples)
        expect(current).to_have_count(1)
        expect(current).to_have_text(re.compile(r"^My open\s+\d+$"))
        link = picker.get_by_role("link", name=f"{saved.name} Everyone 0", exact=True)
        link.focus()
        expect(link).to_be_focused()
        expect(link).to_be_in_viewport()
        expect(link.get_by_text("0", exact=True)).to_be_in_viewport()
        if width < 576:
            assert link.bounding_box()["height"] >= 44
            assert picker.bounding_box()["width"] >= width * 0.8
        assert picker.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", level=1)).to_have_text(saved.name)
        expect(page.locator(".vr-empty-body")).to_be_visible()
        if width < 1200:
            expect(menu).to_be_hidden()
            opener.press("Enter")
            expect(menu).to_be_visible()
        expect(current).to_have_count(1)
        expect(current).to_have_text(f"{saved.name} Everyone 0")
        picker.get_by_role("link", name=re.compile(r"^My open\s")).press("Enter")
        expect(page.get_by_role("heading", level=1)).to_have_text("My open")
        if width < 1200:
            opener.press("Enter")
            current.press("Escape")
            expect(menu).to_be_hidden()
            expect(opener).to_be_focused()
            expect(opener).to_have_attribute("aria-expanded", "false")
    # The same queue stays focused when the open picker becomes a column.
    page.set_viewport_size({"width": 1199, "height": 844})
    opener.press("Enter")
    menu.get_by_role("link", name=re.compile("^All tickets ")).focus()
    page.set_viewport_size({"width": 1200, "height": 844})
    expect(page.locator("#vr-views.show")).to_have_count(0)
    expect(column.get_by_role("link", name=re.compile("^All tickets "))).to_be_focused()
    page.keyboard.press("Control+k")
    expect(page.locator("#vr-menu-search")).to_be_focused()
    page.keyboard.press("Escape")
    expect(column.get_by_role("link", name=re.compile("^All tickets "))).to_be_focused()
    page.set_viewport_size({"width": 1199, "height": 844})
    expect(opener).to_be_focused()
    expect(opener).to_have_attribute("aria-expanded", "false")
    page.get_by_role("button", name="Help", exact=True).click()
    help_drawer = page.get_by_role("dialog", name="Page documentation")
    expect(help_drawer).to_contain_text("Choose another view under Queues")
    assert not page.console_errors


def test_clock_groups_with_laboratories_in_the_workspace(page, view):
    from core.models import UserPreference
    from desk.models import ServiceRequest
    from locations.tests.examples import make_regional_network
    from region_access.models import RegionGrant, RegionPolicy
    from service_levels.models import RequestClock
    from taxonomy.models import RequestCategory

    password = secrets.token_urlsafe(18)
    admin = make_user("regional-reader", password, "admin")
    network = make_regional_network(admin)
    category = RequestCategory.objects.create(name="Delivery", key="delivery")
    for index, code in enumerate(("NORTH", "SOUTH"), 1):
        ticket = ServiceRequest.objects.create(
            number=f"REQ-{index:06d}",
            subject="Regional delivery",
            channel="phone",
            status="waiting_third_party",
            created_by=admin,
            team=network.teams[code],
            category=category,
            laboratory=network.laboratories[code],
            region=network.regions[code],
        )
        RequestClock.objects.create(
            request=ticket,
            resolution_minutes=120,
            resolution_due_at=timezone.now() + timedelta(hours=2),
        )
    RegionGrant.objects.create(user=admin, region=None, granted_by=admin)
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    sign_in(page, admin.username, password)
    page.goto(
        reverse(
            "desk:request-list",
            query={
                "view": "all",
                "q": "Regional delivery",
                "group_by": "laboratory",
                "sort": "clock",
            },
        )
    )
    expect(page.locator("#ticket-list .vr-ticket-group")).to_have_text(
        ["North laboratory", "On track", "South laboratory", "On track"]
    )

    def check_widths():
        for width in (360, 430) if view.phone else (1200, 1280, 1366, 1440):
            page.set_viewport_size({"width": width, "height": 850})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            # Let the grid apply the column defaults for this width before measuring.
            page.evaluate(
                "() => new Promise(ok => requestAnimationFrame(() => requestAnimationFrame(ok)))"
            )
            assert page.locator("#ticket-list .vr-table-wrap").evaluate(
                "el => el.scrollWidth <= el.clientWidth + 1"
            ), width

    if not view.phone:
        check_widths()
        region = page.locator("#ticket-list .vr-ticket-region").first
        expect(region).to_be_visible()
        page.get_by_role("button", name="Columns", exact=True).click()
        dialog = page.get_by_role("dialog", name="Columns", exact=True)
        dialog.get_by_label("Region", exact=True).check()
        page.keyboard.press("Escape")
        expect(region).to_be_hidden()
        expect(page.locator('#ticket-list th[data-vr-col="region"]')).to_be_visible()
    page.get_by_role("button", name="Help", exact=True).click()
    drawer = page.get_by_role("dialog", name="Page documentation")
    expect(drawer).to_contain_text("show Region in its own column")
    drawer.get_by_role("button", name="Close documentation").click()
    UserPreference.objects.create(user=admin, key="desk.split", value=True)
    page.reload()
    check_widths()
    page.get_by_role("link", name="REQ-000001", exact=True).press("Enter")
    heading = page.locator("h1" if view.phone else "#ticket-pane .vr-page-title")
    expect(heading).to_contain_text("REQ-000001")
    page.get_by_role("link", name="Next in list").click()
    expect(heading).to_contain_text("REQ-000002")
    assert not page.console_errors
