"""A staff change after a configured approval, decided on the portal ticket."""

# ruff: noqa: F811 - shared request form fixtures
import pytest
from django.urls import reverse
from helpers import field, sign_in, sign_out
from playwright.sync_api import expect

from approvals.tests.test_runtime import step
from clients.models import PortalAccess
from request_forms.tests.conftest import (  # noqa: F401
    PASSWORD,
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
from request_forms.tests.test_values import portal_raise, staff_raise

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_client_decision_and_change(page, view, pickup, agent, clinic, portal_user):
    page.set_viewport_size(
        {"width": (360 if view.theme == "light" else 430) if view.phone else 1280, "height": 880}
    )
    PortalAccess.objects.filter(user=portal_user).update(approve_organization=True)
    step(pickup, 1, client_approval=True, amount_field=pickup.fields.get(key="count"))
    ticket = staff_raise(agent, pickup, {"count": 14, "courier": "Private courier"}, client=clinic)
    own = portal_raise(portal_user, pickup, {"count": 8})
    sign_in(page, agent.username, PASSWORD)
    page.goto(reverse("desk:request-detail", args=[own.pk]))
    panel = page.locator("section[aria-labelledby=approvals-heading]")
    expect(panel).to_contain_text("No eligible client approver")
    panel.get_by_role("link", name="Record client decision").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    dialog.get_by_role("radio", name="Approve").check()
    field(dialog, "Reason").fill("Within budget.")
    field(dialog, "Received from").fill("Clinic coordinator")
    save = dialog.get_by_role("button", name="Record client decision")
    save.press("Enter")
    expect(field(dialog, "Received via")).to_be_focused()
    field(dialog, "Received via").fill("Phone")
    fits(page)
    save.press("Enter")
    expect(panel).to_contain_text("Clinic coordinator")
    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    page.get_by_role("button", name="More", exact=True).press("Enter")
    page.get_by_role("link", name="Request client approval").press("Enter")
    field(dialog, "Approval title").fill("Tuesday dispatch")
    field(dialog, "What to approve").fill("Can we move dispatch to Tuesday?")
    dialog.get_by_role("button", name="Request client approval").press("Enter")
    expect(panel).to_contain_text("Not yet asked")
    fits(page)
    sign_out(page, "Account" if view.phone else agent.username)
    sign_in(page, portal_user.username, PASSWORD)
    page.goto(reverse("portal:request-detail", args=[ticket.number]))
    summary = page.locator("section[aria-labelledby=client-approval-heading]")
    expect(summary).to_contain_text("Number of coolers")
    expect(summary).to_contain_text("14")
    expect(page.locator("body")).not_to_contain_text("Tuesday dispatch")
    expect(page.locator("body")).not_to_contain_text("Private courier")
    fits(page)
    review = page.get_by_role("link", name="Review client approval")
    review.press("Enter")
    expect(dialog).to_contain_text("Number of coolers")
    dialog.get_by_role("radio", name="Approve").check()
    send = dialog.get_by_role("button", name="Send decision")
    send.press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    expect(dialog.get_by_role("radio", name="Approve")).to_be_checked()
    field(dialog, "Reason").fill("Quantity confirmed.")
    fits(page)
    send.press("Enter")
    expect(summary).to_contain_text("Tuesday dispatch")
    review.press("Enter")
    expect(dialog).to_contain_text("Can we move dispatch to Tuesday?")
    dialog.get_by_role("radio", name="Decline").check()
    field(dialog, "Reason").fill("The clinic is closed that day.")
    send.press("Enter")
    expect(page.locator(".vr-page-meta")).to_contain_text("Declined")
    expect(review).to_have_count(0)
    expect(page.locator("body")).not_to_contain_text("The clinic is closed that day.")
    fits(page)
    assert page.console_errors == []
