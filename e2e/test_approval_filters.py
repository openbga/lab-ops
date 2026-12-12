"""The ticket list filter and the separate approval result in the portal."""

# ruff: noqa: F811 - shared request form fixtures
import re

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_article, open_help
from test_phone_layout import open_filter_sheet

from approvals import workflow
from approvals.tests.test_runtime import details, step
from request_forms.tests.conftest import (  # noqa: F401
    PASSWORD,
    admin,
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

pytestmark = pytest.mark.django_db(transaction=True)


def check_help(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    open_help(page)
    expect(help_article(page)).to_contain_text("Waiting for a decision")
    page.locator("#vr-documentation").get_by_role("button", name="Close documentation").click()


@pytest.mark.parametrize("portal", [False, True])
def test_approval_on_tickets(page, view, pickup, portal_user, admin, portal):
    page.set_viewport_size(
        {"width": (360 if view.theme == "light" else 430) if view.phone else 1280, "height": 880}
    )
    step(pickup, 1, admin)
    waiting = portal_raise(portal_user, pickup, {"count": 1})
    approved = portal_raise(portal_user, pickup, {"count": 2})
    workflow.decide(**details(approved, admin), outcome="changes", reason="PRIVATE-CHANGE")
    sign_in(page, (portal_user if portal else admin).username, PASSWORD)
    page.goto(
        reverse("portal:request-list") if portal else reverse("desk:request-list") + "?view=all"
    )
    table = page.locator("table[data-vr-grid]")
    expect(table.get_by_text("Waiting for a decision", exact=True)).to_be_visible()
    expect(table.get_by_text("Approved", exact=True)).to_be_visible()
    check_help(page)
    if portal:
        table.get_by_role("link", name=approved.number).press("Enter")
        expect(page.locator(".vr-page-meta")).to_contain_text("Approved")
        expect(page.get_by_role("main")).not_to_contain_text("PRIVATE-CHANGE")
        check_help(page)
    else:
        if view.phone:
            open_filter_sheet(page)
        toolbar = page.get_by_role("search", name="Filter tickets")
        toolbar.get_by_role("button", name="More filters").press("Enter")
        pick(field(toolbar, "Approval"), label="Waiting for a decision")
        toolbar.get_by_role("button", name="Apply", exact=True).press("Enter")
        expect(table.locator("tbody tr")).to_have_count(1)
        expect(table.get_by_role("link", name=waiting.number)).to_be_visible()
        expect(page.get_by_role("link", name="Save view")).to_have_attribute(
            "href", re.compile("approval%3Dwaiting")
        )
    assert page.console_errors == []
