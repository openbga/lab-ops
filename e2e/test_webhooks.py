"""Set up outbound webhooks in the browser using a synthetic receiver and delivery."""

import json
import secrets
from pathlib import Path

import pytest
from accessibility import Audit
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, sign_in
from playwright.sync_api import Page, expect

from core.models import Lab
from desk.services import create_request
from inbound.services import connect
from jobs.outbox import MAX_ATTEMPTS
from links.services import create_system
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory
from taxonomy.models import RequestCategory
from webhooks.models import Delivery, Error, Event, State, Subscription

pytestmark = pytest.mark.django_db(transaction=True)

RECEIVER = "example-dispatch-notification-receiver"
RECEIVER_PATH = "/synthetic-receiver-inbox"
RECEIVER_URL = f"https://dispatch.example{RECEIVER_PATH}"
TICKET_SUBJECT = "Example request subject for the desk only"
TICKET_NOTE = "Example request note for the desk only"


def allow_receiver(settings, system):
    settings.WEBHOOK_DESTINATIONS = json.dumps(
        {RECEIVER: {"system": system.key, "url": RECEIVER_URL}}
    )


def _snapshot(page, request, view, state, *, scroll_to=None):
    if directory := request.config.getoption("--screenshots-dir"):
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        width = "phone" if view.phone else "desktop"
        if scroll_to is not None:
            scroll_to.evaluate("el => el.scrollIntoView({block: 'center'})")
        page.screenshot(
            path=output / f"webhooks-{state}-{width}-{view.theme}.png", full_page=scroll_to is None
        )


def _no_horizontal_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def _open_help(button, topic):
    button.press("Enter")
    panel = button.page.get_by_role("dialog", name="Page documentation")
    article = panel.locator("[data-vr-documentation-id]")
    expect(article).to_have_attribute("data-vr-documentation-id", topic)
    expect(article.get_by_role("heading", level=2)).to_be_focused()
    expect(article).not_to_contain_text(RECEIVER_PATH)
    return panel


def _close_help(panel, button):
    panel.page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(button).to_be_focused()


def test_webhook_registration_edit_stop_and_delivery_status(page: Page, view, request, settings):
    Lab.objects.get_or_create(pk=1, defaults={"name": "Example laboratory"})
    PerformingLaboratory.objects.get_or_create(
        pk=INITIAL_LABORATORY_ID, defaults={"name": "Example laboratory", "code": "EX"}
    )
    password = secrets.token_urlsafe(18)
    admin = make_user("webhook-admin", password, "admin")
    system = create_system(actor=admin, key="example-dispatch", name="Example dispatch system")
    connection = connect(actor=admin, system_id=system.pk)
    settings.WEBHOOK_DESTINATIONS = ""
    group = RequestCategory.objects.create(key="example-requests", name="Example requests")
    category = RequestCategory.objects.create(
        key="example-ticket", name="Example ticket", parent=group
    )
    ticket = create_request(
        actor=admin,
        category=category,
        subject=TICKET_SUBJECT,
        first_entry_kind="note",
        first_entry_body=TICKET_NOTE,
        channel="email",
    )

    # Any accidental browser navigation to the synthetic receiver stays local to Playwright.
    page.context.route("https://dispatch.example/**", lambda route: route.abort())
    sign_in(page, admin.username, password)
    page.goto(reverse("inbound_admin:detail", args=[system.pk]))
    page.get_by_role("link", name="Outbound webhooks", exact=True).press("Enter")
    expect(page.get_by_role("heading", name="Outbound webhooks", exact=True)).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    main = page.get_by_role("main")
    expect(main.get_by_text("No receivers configured", exact=True)).to_be_visible()
    _snapshot(page, request, view, "empty")

    allow_receiver(settings, system)
    page.reload()
    expect(main.get_by_text("No deliveries yet", exact=False)).to_be_visible()
    expect(main.get_by_text("dispatch.example", exact=False)).to_be_visible()
    receivers = main.get_by_role("region", name="Receivers", exact=True)
    receiver = receivers.get_by_role("row").filter(has_text=RECEIVER)
    expect(receiver.get_by_text("Available", exact=True)).to_be_visible()
    assert RECEIVER_PATH not in page.content()
    _no_horizontal_overflow(page)
    _snapshot(page, request, view, "available")

    help_button = page.locator(".vr-topbar [data-vr-documentation-toggle]")
    help_panel = _open_help(help_button, "webhooks-detail")
    expect(help_panel.get_by_role("heading", name="Outbound webhooks", exact=True)).to_be_visible()
    _snapshot(page, request, view, "help")
    _close_help(help_panel, help_button)

    audit = Audit(page, view)
    register = receiver.get_by_role("link", name=f"Register webhook {RECEIVER}", exact=True)
    register.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    form_help = dialog.get_by_role("button", name="Help", exact=True)
    opened = dialog.get_by_role("checkbox", name="Ticket opened", exact=True)
    expect(dialog.get_by_role("heading", name="Register webhook", exact=True)).to_be_visible()
    expect(opened).to_be_focused()
    _close_help(_open_help(form_help, "webhooks-configure"), form_help)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(register).to_be_focused()

    register.press("Enter")
    expect(opened).to_be_focused()
    opened.press("Space")
    expect(opened).to_be_checked()
    save = dialog.get_by_role("button", name="Register webhook", exact=True)
    save.press("Enter")
    reason = field(dialog, "Reason")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(opened).to_be_checked()
    assert RECEIVER_PATH not in page.content()
    _no_horizontal_overflow(page)
    _snapshot(page, request, view, "register-validation", scroll_to=reason)
    audit.check_rendered("webhooks:configure")
    reason.fill("Start sending example ticket events.")
    save.press("Enter")
    expect(dialog).to_be_hidden()
    expect(main.get_by_text("Webhook registered.", exact=True)).to_be_visible()
    expect(receiver.get_by_text("Active", exact=True)).to_be_visible()

    receiver.get_by_role("link", name=f"Edit webhook {RECEIVER}", exact=True).press("Enter")
    expect(dialog.get_by_role("heading", name="Edit webhook", exact=True)).to_be_visible()
    expect(opened).to_be_focused()
    _close_help(_open_help(form_help, "webhooks-configure"), form_help)
    expect(opened).to_be_checked()
    closed = dialog.get_by_role("checkbox", name="Ticket closed", exact=True)
    closed.check()
    reason.fill("Include closed example tickets.")
    dialog.get_by_role("button", name="Save changes", exact=True).press("Enter")
    expect(main.get_by_text("Webhook saved.", exact=True)).to_be_visible()
    subscription = Subscription.objects.get(connection=connection, destination=RECEIVER)
    assert set(subscription.events) == {Event.OPENED, Event.CLOSED}

    # Seed only the displayed outcome. This journey does not run a transport or scheduler.
    Delivery.objects.create(
        subscription=subscription,
        subscription_revision=subscription.revision,
        event=Event.OPENED,
        ticket=ticket,
        number=ticket.number,
        revision=ticket.revision,
        state=State.FAILED,
        attempts=MAX_ATTEMPTS,
        last_attempt_at=timezone.now(),
        last_error=Error.UNAVAILABLE,
    )
    page.reload()
    recent = main.get_by_role("region", name="Recent deliveries", exact=True)
    expect(recent.get_by_text("Failed", exact=True)).to_be_visible()
    expect(recent.get_by_text("Ticket opened", exact=True)).to_be_visible()
    expect(recent.get_by_text("Receiver unavailable", exact=True)).to_be_visible()
    assert RECEIVER_PATH not in page.content()
    expect(main).not_to_contain_text(TICKET_SUBJECT)
    expect(main).not_to_contain_text(TICKET_NOTE)
    expect(recent).not_to_contain_text(ticket.number)
    _no_horizontal_overflow(page)
    _snapshot(page, request, view, "active-failed", scroll_to=recent if view.phone else None)
    audit.check("webhooks:detail")

    receiver.get_by_role("link", name=f"Stop webhook {RECEIVER}", exact=True).press("Enter")
    expect(dialog.get_by_role("heading", name="Stop webhook", exact=True)).to_be_visible()
    expect(reason).to_be_focused()
    _close_help(_open_help(form_help, "webhooks-stop"), form_help)
    audit.check_rendered("webhooks:stop")
    reason.fill("End the example pilot.")
    dialog.get_by_role("button", name="Stop webhook", exact=True).press("Enter")
    expect(main.get_by_text("Webhook stopped.", exact=True)).to_be_visible()
    expect(receiver.get_by_text("Stopped", exact=True)).to_be_visible()
    expect(recent.get_by_text("Failed", exact=True)).to_be_visible()
    subscription.refresh_from_db()
    assert subscription.events == []
    _snapshot(page, request, view, "stopped")

    if view.phone:
        for width in (360, 430):
            page.set_viewport_size({"width": width, "height": view.viewport["height"]})
            _no_horizontal_overflow(page)
            for region in (receivers, recent):
                table = region.get_by_role("table")
                assert table.evaluate("el => el.scrollWidth <= el.parentElement.clientWidth + 1")
    page.goto(reverse("jobs:overview"))
    expect(main.get_by_role("row").filter(has_text="Send webhooks")).to_be_visible()
    _no_horizontal_overflow(page)
    audit.finish({"webhooks:detail", "webhooks:configure", "webhooks:stop"})
    assert page.console_errors == []
