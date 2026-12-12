"""One monthly grouping in the staff directory and Desk reports."""

import pytest
from conftest import View
from django.urls import reverse
from helpers import field
from playwright.sync_api import Page, expect

from accounts.models import User
from clients.models import Client, ClientSite
from desk.models import ServiceRequest
from desk.problem_reasons.models import ProblemReason
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db(transaction=True)


def test_problem_reason_month(page: Page, sign_in_as, view: View):
    sign_in_as("supervisor")
    actor = User.objects.get(username="demo_supervisor")
    team = Team.objects.first()
    category = RequestCategory.objects.get(key="sample-problem")
    client = Client.objects.create(name="Example North")
    site = ClientSite.objects.create(client=client, name="North office", code="NO")
    reason = ProblemReason.objects.create(
        category=category, updated_by=actor, name="Example administrative follow-up"
    )
    ServiceRequest.objects.create(
        created_by=actor,
        team=team,
        laboratory=team.laboratory,
        category=category,
        client=client,
        site=site,
        problem_reason=reason,
        subject="Example request",
        channel="email",
    )
    for url in (reverse("desk:reports"), reverse("clients:client-detail", args=[client.pk])):
        page.goto(f"{url}#problem-reasons")
        panel = page.get_by_role("region", name="Problem reasons", exact=True)
        row = panel.get_by_role("row").filter(has_text=reason.name)
        expect(row).to_contain_text("North office (NO)")
        expect(panel.get_by_role("button", name="Download CSV")).to_have_count(
            int(url == reverse("desk:reports"))
        )
        for width in (360, 430) if view.phone else (1280, 1366):
            page.set_viewport_size({"width": width, "height": view.viewport["height"]})
            expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
            assert page.evaluate("document.documentElement.scrollWidth") <= width
            assert panel.locator(".vr-table-wrap").evaluate("e => e.scrollWidth <= e.clientWidth")
            if view.phone:
                expect(row.get_by_role("cell", name=reason.name)).to_have_attribute(
                    "data-vr-label", "Problem reason"
                )
    month = field(page, "Month")
    month.fill("2000-01")
    month.press("Enter")
    expect(panel.get_by_text("No activity this month")).to_be_visible()
    month.fill("2000-13")
    month.press("Enter")
    expect(month).to_be_focused()
    expect(panel.get_by_text("Enter a valid calendar month.")).to_be_visible()
    assert page.console_errors == []
