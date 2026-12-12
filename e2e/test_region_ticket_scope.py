"""The team removal dialog must not disclose a count of tickets outside the viewer's scope."""

import secrets

import pytest
from django.urls import reverse
from helpers import make_user, sign_in
from playwright.sync_api import Page, expect

from desk.models import ServiceRequest
from locations.models import Region
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory
from teams.models import TeamMembership, ensure_default_team

pytestmark = pytest.mark.django_db(transaction=True)


def test_supervisor_sees_only_their_region_on_the_team_page(page: Page):
    password = secrets.token_urlsafe(18)
    supervisor = make_user("regional-manager", password, "supervisor")
    member = make_user("courier", password, "technical")
    region = Region.objects.create(name="West")
    team = ensure_default_team()
    TeamMembership.objects.create(team=team, user=member)
    RegionGrant.objects.create(user=supervisor, granted_by=supervisor, region=region)
    RegionPolicy.objects.create(is_enabled=True)
    category = RequestCategory.objects.create(name="Dispatch", key="dispatch")
    for location in (region, None):
        ServiceRequest.objects.create(
            region=location,
            team=team,
            assignee=member,
            created_by=member,
            category=category,
            subject="Delivery request",
            channel="phone",
        )
    sign_in(page, supervisor.username, password)
    page.goto(reverse("teams:team-detail", args=[team.pk]))
    row = page.get_by_role("row").filter(has_text="courier")
    expect(row.get_by_role("cell", name="1", exact=True)).to_be_visible()
    remove = row.get_by_role("button", name="Remove E2E courier")
    for width in (360, 430, 1280):
        page.set_viewport_size({"width": width, "height": 840})
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            remove.press("Enter")
            dialog = page.get_by_role("dialog")
            # Bootstrap moves focus after its opening transition, when Escape can close it.
            expect(dialog).to_be_focused()
            expect(dialog).to_contain_text("including any you cannot see")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            page.keyboard.press("Escape")
            expect(dialog).not_to_be_visible()
            expect(remove).to_be_focused()
    page.locator("[data-vr-documentation-toggle]").first.click()
    expect(page.locator("#vr-documentation")).to_contain_text("counts only those you can read")
    assert not page.console_errors
