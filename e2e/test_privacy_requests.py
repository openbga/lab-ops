"""Work an example request from registration through decision, notification and verification."""

import secrets
from datetime import timedelta
from pathlib import Path

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_article, open_help

from core.modules import set_enabled
from desk import services as desk_services
from desk.models import Channel, EntryKind
from privacy import services
from privacy.models import CheckKind, PrivacyRequest, Verification
from privacy.permissions import CAPABILITY
from request_forms.definition import read
from request_forms.models import RequestTemplate
from request_forms.services import create_request_with_form
from taxonomy.services import load_presets

pytestmark = pytest.mark.django_db(transaction=True)


def _route(name, *args):
    return reverse(f"privacy:{name}", args=args)


def _capture(page, view, request, name):
    widths = (360, 390, 430) if view.phone else (1280, 1366, 1440)
    for width in widths:
        page.set_viewport_size({**view.viewport, "width": width})
        assert page.evaluate(
            "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
        ), f"{name} overflows at {width}px"
        if name == "privacy-request":
            wrap = page.get_by_role("table", name="Identity and authority checks").locator(
                "xpath=.."
            )
            assert wrap.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), (
                f"Check history overflows at {width}px"
            )
    page.set_viewport_size(view.viewport)
    if directory := request.config.getoption("--screenshots-dir"):
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        device = "phone" if view.phone else "desktop"
        page.screenshot(path=output / f"{name}-{view.theme}-{device}.png", full_page=True)


def test_privacy_request_and_logged_contact_check(page, view, request):
    password = secrets.token_urlsafe(24)
    admin = make_user("privacy_setup", password, "admin")
    worker = make_user("privacy_worker", password, "supervisor")
    worker.user_permissions.add(Permission.objects.get(codename=CAPABILITY))
    set_enabled(
        actor=admin, key="privacy", enabled=True, expected_revision=0, reason="Example setup."
    )
    load_presets(actor=admin, keys=["privacy"])
    services.add_method(actor=admin, kind=CheckKind.IDENTITY, name="Call to number on file")
    services.add_method(actor=admin, kind=CheckKind.IDENTITY, name="Code supplied by caller")
    services.add_method(actor=admin, kind=CheckKind.AUTHORITY, name="Representation on file")
    template = RequestTemplate.objects.get(key="privacy-access")
    ticket = create_request_with_form(
        actor=worker,
        template=template,
        expected_definition=read(template).token,
        values={},
        subject="Example request for an electronic copy",
        channel=Channel.PHONE,
        first_entry_kind=EntryKind.NOTE,
    )
    contact = desk_services.add_entry(
        actor=worker,
        request=ticket,
        expected_revision=ticket.revision,
        kind=EntryKind.CONTACT,
        body="Confirmed the delivery preference over a synthetic call.",
        contact={"channel": "phone", "direction": "to_client", "outcome": "spoke_with"},
    )

    sign_in(page, admin.username, password)
    page.goto(_route("settings"))
    dialog = page.locator("#vr-form-dialog")
    response_period = page.get_by_role("link", name="Set response period for Access to records")
    response_period.focus()
    response_period.press("Enter")
    expect(field(dialog, "Response period")).to_be_focused()
    field(dialog, "Response period").fill("11")
    field(dialog, "Reason").fill("Example laboratory decision.")
    dialog.get_by_role("button", name="Set response period").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("row", name="Access to records")).to_contain_text("11 calendar days")
    _capture(page, view, request, "privacy-settings")
    page.wait_for_load_state("networkidle")
    page.context.clear_cookies()
    sign_in(page, worker.username, password)

    page.goto(_route("request-list"))
    expect(page.get_by_role("heading", level=1, name="Privacy requests")).to_be_visible()
    if view.phone:
        page.get_by_role("button", name="Filter and sort").click()
    pick(field(page, "Stage"), label="Needs registration")
    page.get_by_role("button", name="Apply", exact=True).click()
    expect(page.get_by_role("row", name=ticket.number)).to_contain_text("Needs registration")
    _capture(page, view, request, "privacy-requests")
    page.get_by_role("link", name=ticket.number, exact=True).click()

    register = page.get_by_role("link", name="Register privacy request")
    register.focus()
    register.press("Enter")
    expect(field(dialog, "Date received")).to_be_focused()
    registration = dialog.get_by_role("button", name="Register privacy request")
    today = timezone.localdate()
    received = (today - timedelta(days=10)).isoformat()
    field(dialog, "Date received").fill(received)
    _capture(page, view, request, "privacy-register")
    field(dialog, "Date received").clear()
    registration.click()
    expect(field(dialog, "Date received")).to_be_focused()
    field(dialog, "Date received").fill(received)
    registration.click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Awaiting decision", exact=True).first).to_be_visible()

    page.get_by_role("link", name="Extend due date").click()
    field(dialog, "Revised due date").fill((today + timedelta(days=6)).isoformat())
    field(dialog, "Reason for extension").fill("The example copy is in an archived folder.")
    dialog.get_by_role("button", name="Extend due date").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Original due date", exact=True)).to_be_visible()

    page.get_by_role("link", name="Record decision").click()
    field(dialog, "Decision").fill("Approved an electronic copy.")
    dialog.get_by_role("button", name="Record decision").click()
    expect(dialog).to_be_hidden()
    page.get_by_role("link", name="Record notification").click()
    field(dialog, "Date person notified").fill(today.isoformat())
    dialog.get_by_role("button", name="Record notification").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Notified", exact=True)).to_be_visible()

    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    logged_contact = page.locator(f"#contact-{contact.pk}")
    logged_contact.get_by_role("link", name="Record identity and authority check").click()
    expect(dialog).to_contain_text("Phone contact")
    pick(field(dialog, "Identity check"), label="Call to number on file")
    pick(field(dialog, "Authority check"), label="Representation on file")
    _capture(page, view, request, "privacy-record-check")
    dialog.get_by_role("button", name="Record check").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Check recorded.", exact=True)).to_be_visible()

    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("link", name="Privacy request", exact=True).click()
    checks = page.get_by_role("table", name="Identity and authority checks")
    expect(checks).to_contain_text("Call to number on file")
    checks.get_by_role("link", name="Correct check").click()
    pick(field(dialog, "Identity check"), label="Code supplied by caller")
    field(dialog, "Reason for correction").fill("Used the second listed example method.")
    dialog.get_by_role("button", name="Correct check").click()
    expect(dialog).to_be_hidden()
    expect(checks).to_contain_text("Code supplied by caller")
    expect(checks).to_contain_text("Corrected")
    _capture(page, view, request, "privacy-request")

    open_help(page)
    expect(help_article(page)).to_contain_text("Review the dates, decision and checks")
    assert PrivacyRequest.objects.filter(ticket=ticket).count() == 4
    assert Verification.objects.filter(ticket=ticket, contact=contact).count() == 2
    assert page.console_errors == []
