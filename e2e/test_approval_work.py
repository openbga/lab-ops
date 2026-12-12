"""To decide on staff tickets, including the shared form dialog and the history."""

# ruff: noqa: F811 - shared request-form fixtures
import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_documentation import help_article, open_help

from approvals.tests.test_runtime import step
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


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_staff_decide_recheck_and_withdraw(page, view, pickup, admin, portal_user):
    page.set_viewport_size(
        {"width": (360 if view.theme == "light" else 430) if view.phone else 1280, "height": 880}
    )
    step(pickup, 1, admin, target_hours=2)
    ticket = portal_raise(portal_user, pickup, {"count": 4})
    sign_in(page, admin.username, PASSWORD)
    page.goto(reverse("approvals:todo"))
    expect(page.get_by_role("heading", name="To decide", level=1)).to_be_visible()
    fits(page)
    open_help(page)
    expect(help_article(page)).to_contain_text("To decide")
    page.locator("#vr-documentation").get_by_role("button", name="Close documentation").click()
    page.get_by_role("link", name=ticket.number, exact=True).press("Enter")
    panel = page.locator("section[aria-labelledby=approvals-heading]")
    expect(panel).to_contain_text("Waiting for a decision")
    fits(page)
    panel.get_by_role("link", name="Record approval decision").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    dialog.locator("[data-vr-documentation-toggle]").click()
    expect(help_article(page)).to_contain_text("Record approval decision")
    page.locator("#vr-documentation").get_by_role("button", name="Close documentation").click()
    dialog.get_by_role("radio", name="Approved with changes").check()
    field(dialog, "Reply to client").fill("Please use the new pickup address.")
    submit = dialog.get_by_role("button", name="Record approval decision")
    submit.press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    expect(field(dialog, "Reply to client")).to_have_value("Please use the new pickup address.")
    field(dialog, "Reason").fill("Dispatch changed the route.")
    fits(page)
    submit.press("Enter")
    expect(panel).to_contain_text("Approved with changes")
    expect(panel).to_contain_text("Dispatch changed the route.")
    expect(page.get_by_text("Please use the new pickup address.", exact=True)).to_be_visible()
    panel.get_by_role("link", name="Ask again").click()
    field(dialog, "Reason").fill("Another address change.")
    dialog.get_by_role("button", name="Ask again").press("Enter")
    expect(panel).to_contain_text("Another address change.")
    panel.get_by_role("link", name="Withdraw request").click()
    field(dialog, "Reason").fill("Cancelled by the requester.")
    dialog.get_by_role("button", name="Withdraw request").press("Enter")
    expect(panel).to_contain_text("Cancelled by the requester.")
    panel.locator("summary").press("Enter")
    expect(panel.get_by_text("Dispatch changed the route.", exact=True)).to_be_visible()
    fits(page)
    assert page.console_errors == []
