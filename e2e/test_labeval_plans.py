"""Draft and approve a software plan in the browser with a synthetic supplier file."""

import secrets

import pytest
from conftest import View
from django.contrib.auth.models import Permission
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature

from accounts.roles import VALIDATION_PLAN_CAPABILITY
from core.models import LabModule
from labeval import plans, register

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page, dialog=None):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if dialog:
        assert dialog.locator(".modal-body").evaluate("el => el.scrollWidth <= el.clientWidth")


def test_planning_through_approval(page: Page, view: View):
    LabModule.objects.create(key="labeval", is_enabled=True)
    password = secrets.token_urlsafe(20)
    user = make_user("plan_lead", password, "supervisor")
    user.user_permissions.add(Permission.objects.get(codename=VALIDATION_PLAN_CAPABILITY))
    level = register.add_risk_level(actor=user, name="Review", rank=1)
    system = register.register_system(
        actor=user,
        owner=user,
        name="Dispatch register",
        label="3.2",
        supplier="Example",
        configuration="Read only",
        intended_use="List outstanding deliveries",
        risk_level=level,
        risk_reason="Staff reconcile totals daily.",
    )
    version = system.versions.get()
    sign_in(page, user.username, password)
    page.goto(reverse("labeval:plan-list", args=[system.pk, version.pk]))
    expect(page.get_by_text("No plan for this version")).to_be_visible()
    fits(page)
    dialog = page.locator("#vr-form-dialog")
    page.get_by_role("link", name="New validation plan").first.press("Enter")
    field(dialog, "Testing approach").fill("Use supplier checks of unchanged functions.")
    field(dialog, "Reason").fill("Assess the delivery summary before use.")
    dialog.get_by_role("button", name="Create plan").click()
    expect(page.get_by_role("button", name="Approve plan").first).to_be_disabled()
    page.get_by_role("link", name="Add requirement").click()
    field(dialog, "Requirement").fill("Count deliveries by route.")
    pick(field(dialog, "Risk level"), label="Review")
    pick(field(dialog, "How to check it"), label="Supplier evidence")
    dialog.get_by_role("button", name="Add requirement").click()
    expect(dialog.get_by_text("Attach the evidence you are relying on.").last).to_be_visible()
    expect(field(dialog, "Requirement")).to_have_value("Count deliveries by route.")
    field(dialog, "Reason or test notes").fill("Matches the unchanged export format.")
    field(dialog, "Reason").fill("Verify the totals on each delivery route.")
    dialog.locator("input[type=file]").set_input_files(
        {"name": "summary.txt", "mimeType": "text/plain", "buffer": b"Example summary"}
    )
    fits(page, dialog)
    dialog.get_by_role("button", name="Add requirement").click()
    expect(page.get_by_text("Requirement added.", exact=True)).to_be_visible()
    fits(page)
    page.get_by_role("link", name="Approve plan", exact=True).first.press("Enter")
    expect(dialog.get_by_role("link", name="summary.txt")).to_be_visible()
    fits(page, dialog)
    expect(dialog.get_by_text("Changes since the last signature", exact=True)).to_be_visible()
    field(dialog, "Reason").fill("The check covers the unchanged route totals.")
    fill_signature(page, user.username, password)
    dialog.get_by_role("button", name="Sign approval").click()
    expect(page.get_by_text("Validation plan approved.", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Coverage", exact=True).first).to_be_visible()
    expect(page.get_by_role("link", name="Add requirement")).to_have_count(0)
    assert plans.approved_plan(version)
    fits(page)
    if view.phone:
        for width in [360, 430]:
            page.set_viewport_size({"width": width, "height": 800})
            fits(page)
    else:
        page.set_viewport_size({"width": 1280, "height": 800})
        fits(page)
    page.get_by_role("button", name="Help", exact=True).click()
    drawer = page.get_by_role("dialog", name="Page documentation")
    expect(drawer.get_by_text("Prepare a draft for approval")).to_be_visible()
    drawer.get_by_role("button", name="Close documentation").click()
    assert not page.console_errors
