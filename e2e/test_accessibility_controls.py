"""Check controls in their open, focused and validation states."""

import pytest
from accessibility import Audit
from conftest import demo_password
from django.urls import reverse
from helpers import field, make_user
from playwright.sync_api import expect
from test_documentation import open_help

from core.models import Lab
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

pytestmark = pytest.mark.django_db(transaction=True)


def test_help_and_calendar_accessibility(page, view):
    Lab.objects.create(name="Example laboratory")
    PerformingLaboratory.objects.get_or_create(
        pk=INITIAL_LABORATORY_ID, defaults={"name": "Example laboratory", "code": "EX"}
    )
    password = demo_password()
    manager = make_user("example_manager", password, "admin")
    audit = Audit(page, view)
    audit.sign_in(manager.username, password)
    page.goto(reverse("lab-profile", args=[INITIAL_LABORATORY_ID]))

    open_help(page)
    panel = page.locator("#vr-documentation")
    expect(panel.get_by_role("heading", level=2)).to_be_focused()
    audit.check("lab-profile")
    panel.get_by_role("button", name="Close documentation").press("Enter")
    expect(panel).to_be_hidden()
    expect(page.locator(".vr-topbar [data-vr-documentation-toggle]")).to_be_focused()

    page.get_by_role("link", name="Add certificate", exact=True).first.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    # A fragment opens over the profile without changing its address.
    route = "lab-certificate-create"
    expect(dialog.locator("[data-vr-form-page]")).to_have_attribute(
        "data-vr-form-url", reverse(route, args=[INITIAL_LABORATORY_ID])
    )
    date = field(dialog, "Valid from")
    expect(date).to_be_enabled()
    date.press("Alt+ArrowDown")
    calendar = dialog.get_by_role("dialog", name="Choose a date")
    expect(calendar).to_be_visible()
    expect(date).to_have_attribute("aria-expanded", "true")
    audit.check_rendered(route)
    page.keyboard.press("Escape")
    expect(date).to_be_focused()
    expect(date).to_have_attribute("aria-expanded", "false")

    field(dialog, "Issuing authority").fill("Example board")
    field(dialog, "Certificate or laboratory ID").fill("EX-001")
    date.fill("2099-02-30")
    dialog.get_by_role("button", name="Add certificate", exact=True).press("Enter")
    expect(date).to_have_attribute("aria-invalid", "true")
    audit.check_rendered(route)
    audit.finish({"lab-profile", "lab-certificate-create"})
