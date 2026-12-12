"""Review and download desk reports using the shared staff shell and month form."""

import csv
from datetime import timedelta
from io import StringIO
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import field
from playwright.sync_api import Page, expect

from accounts.models import User
from clients.models import Client
from desk.report_forms import month_key
from desk.tests.test_contract import new_request
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db(transaction=True)


def test_month_selection_help_and_csv(page: Page, sign_in_as, view: View):
    sign_in_as("technical" if view.phone else "supervisor")
    organization = Client.objects.create(name="Willow Creek Medical Centre")
    new_request(
        User.objects.get(username="demo_technical"),
        RequestCategory.objects.get(key="pickup"),
        team=Team.objects.get(slug="technical"),
        client=organization,
    )
    page.goto(reverse("desk:reports"))
    expect(page.get_by_role("heading", level=1, name="Desk reports")).to_be_visible()
    current = timezone.localdate(timezone.now(), timezone.get_default_timezone())
    previous = current.replace(day=1) - timedelta(days=1)
    expect(field(page, "Month")).to_have_value(month_key(current))
    expect(page.get_by_text("to date", exact=False).first).to_be_visible()

    service = page.get_by_role("region", name="Service by client", exact=True)
    row = service.get_by_role("row").filter(has_text=organization.name)
    expect(row.get_by_role("cell").first).to_have_text("1")
    expect(service.get_by_role("button", name="Download CSV")).to_have_accessible_description(
        "Service by client"
    )
    if view.phone:
        expect(row.get_by_role("cell").nth(3)).to_have_attribute(
            "data-vr-label", "First responses pending"
        )
    for width in (360, 390, 430) if view.phone else (1280, 1366):
        page.set_viewport_size({"width": width, "height": view.viewport["height"]})
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        assert service.locator(".vr-table-wrap").evaluate(
            "box => box.scrollWidth <= box.clientWidth"
        )
        assert page.locator("html").get_attribute("data-bs-theme") == view.theme

    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    article = page.locator('#vr-documentation [data-vr-documentation-id="desk-reports"]')
    expect(article.get_by_text("Review a month's desk activity", exact=True)).to_be_visible()
    page.get_by_role("button", name="Close documentation").click()

    page.get_by_role("link", name="Previous month").click()
    expect(field(page, "Month")).to_have_value(month_key(previous))
    assert parse_qs(urlsplit(page.url).query)["month"] == [month_key(previous)]

    field(page, "Month").fill("2026-99")
    field(page, "Month").press("Enter")
    expect(field(page, "Month")).to_have_value("2026-99")
    expect(field(page, "Month")).to_be_focused()
    expect(page.get_by_text("Enter a valid calendar month.")).to_be_visible()
    expect(page.get_by_role("button", name="Download CSV")).to_have_count(0)

    field(page, "Month").fill("2000-01")
    field(page, "Month").press("Enter")
    expect(page.get_by_text("January 2000", exact=True)).to_be_visible()
    targets = page.get_by_role("region", name="Service targets", exact=True)
    table = targets.get_by_role("table")
    expect(table.get_by_role("rowheader", name="First response")).to_be_visible()
    if view.phone:
        expect(table.get_by_role("cell").first).to_have_attribute("data-vr-label", "Met")
    export = targets.get_by_role("button", name="Download CSV")
    expect(export).to_have_accessible_description("Service targets")
    with page.expect_download() as download:
        export.press("Enter")
    assert download.value.suggested_filename == "desk-targets-2000-01.csv"
    csv_text = download.value.path().read_text(encoding="utf-8-sig")
    assert list(csv.reader(StringIO(csv_text))) == [
        ["Target", "Met", "Missed", "Pending"],
        ["First response", "0", "0", "0"],
        ["Resolution", "0", "0", ""],
    ]
    assert page.console_errors == []
