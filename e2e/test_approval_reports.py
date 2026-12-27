"""Open monthly approval counts from Desk reports at desktop and phone widths."""

# ruff: noqa: F811 - shared request-form fixtures
import csv
from datetime import datetime, time, timedelta
from io import StringIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_documentation import help_article, open_help

from approvals import workflow
from approvals.tests.test_runtime import details, step
from desk.report_forms import month_key
from desk.story import happened_at
from request_forms.tests.conftest import (  # noqa: F401
    PASSWORD,
    admin,
    agent,
    catalog,
    clinic,
    group,
    logistics,
    make_user,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_values import portal_raise
from teams.models import TeamMembership

pytestmark = pytest.mark.django_db(transaction=True)


def test_month_report_navigation_help_and_csv(
    page: Page, view: View, request, pickup, admin, agent, portal_user, logistics
):
    zone = timezone.get_default_timezone()
    current = timezone.localdate(timezone.now(), zone)
    previous = current.replace(day=1) - timedelta(days=1)
    month = month_key(previous)
    started = datetime.combine(previous.replace(day=5), time(12), zone)

    number = pickup.fields.get(key="count")
    pickup.reporting_field = number
    pickup.name = "Temperature-controlled specimen pickup"
    pickup.save(update_fields=["reporting_field", "name"])
    approval = step(pickup, 1, admin, target_hours=1)
    approval.name = "Review requested pickup window"
    approval.save(update_fields=["name"])
    pickup.task_recipes.create(key="dispatch", title="Arrange pickup")
    with happened_at(started):
        ticket = portal_raise(portal_user, pickup, {"count": 4})
    with happened_at(started + timedelta(hours=2)):
        workflow.decide(
            **details(ticket, admin), outcome="changes", reason="Use the afternoon pickup window"
        )

    if view.phone:
        TeamMembership.objects.create(team=logistics, user=agent, is_lead=True)
    sign_in(page, (agent if view.phone else admin).username, PASSWORD)
    page.goto(reverse("desk:reports"))
    expect(field(page, "Month")).to_have_value(month_key(current))
    month_panel = page.get_by_role("region", name="Reporting month")
    month_panel.get_by_role("link", name="Previous month").press("Enter")
    month_panel.get_by_role("link", name="Request and approval counts").press("Enter")
    expect(page.get_by_role("heading", level=1, name="Request and approval counts")).to_be_visible()
    expect(field(page, "Month")).to_have_value(month)
    assert parse_qs(urlsplit(page.url).query)["month"] == [month]
    expect(month_panel.get_by_role("link", name="Desk reports", exact=True)).to_have_attribute(
        "href", f"{reverse('desk:reports')}?month={month}"
    )

    totals = page.get_by_role("region", name="Totals by outcome")
    expect(totals.get_by_role("cell", name="Approved with changes")).to_be_visible()
    steps = page.get_by_role("region", name="Approval steps")
    expect(steps.get_by_role("rowheader", name=pickup.name)).to_be_visible()
    expect(steps.get_by_role("cell", name=approval.name, exact=False)).to_be_visible()
    expect(steps.get_by_role("cell", name="2:00:00")).to_have_count(2)
    widths = (430, 360) if view.phone else (1366, 1280)
    for width in widths:
        page.set_viewport_size({"width": width, "height": view.viewport["height"]})
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        assert page.locator("html").get_attribute("data-bs-theme") == view.theme
        assert steps.locator(".vr-table-wrap").evaluate("box => box.scrollWidth <= box.clientWidth")
    if view.phone:
        expect(totals.get_by_role("cell", name="Approved with changes")).to_have_attribute(
            "data-vr-label", "Outcome"
        )

    if directory := request.config.getoption("--screenshots-dir"):
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        width = widths[-1]
        page.screenshot(path=output / f"approval-counts-{view.theme}-{width}.png", full_page=True)

    open_help(page)
    expect(help_article(page)).to_have_attribute(
        "data-vr-documentation-id", "desk-approval-reports"
    )
    expect(help_article(page)).to_contain_text("Review a month's approval activity")
    page.get_by_role("button", name="Close documentation").click()

    page.get_by_role("button", name="On this page").press("Enter")
    expect(page.locator("#vr-context.show")).to_be_visible()
    expect(page.get_by_role("dialog", name="On this page")).to_be_focused()
    page.get_by_role("navigation", name="On this page").get_by_role(
        "link", name="Totals by outcome"
    ).press("Enter")
    expect(page.locator("#vr-context")).to_be_hidden()
    expect(page.locator(".offcanvas-backdrop")).to_have_count(0)
    expect(totals.get_by_role("heading", name="Totals by outcome")).to_be_focused()
    export = totals.get_by_role("button", name="Download CSV")
    expect(export).to_have_accessible_description("Totals by outcome")
    with page.expect_download() as download:
        export.press("Enter")
    assert download.value.suggested_filename == f"desk-approval-totals-{month}.csv"
    csv_text = download.value.path().read_text(encoding="utf-8-sig")
    rows = list(csv.DictReader(StringIO(csv_text)))
    assert len(rows) == 1 and rows[0]["Total"] == "4"

    field(page, "Month").fill("2026-99")
    field(page, "Month").press("Enter")
    expect(field(page, "Month")).to_have_value("2026-99")
    expect(field(page, "Month")).to_be_focused()
    expect(page.get_by_text("Enter a valid calendar month.")).to_be_visible()
    expect(page.get_by_role("button", name="Download CSV")).to_have_count(0)
    assert page.console_errors == []
