"""Staff time in the shared dialogs, ticket composer and split view."""

import os
import secrets
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect
from test_ticket_workspace import toggle

from desk import services
from taxonomy.models import RequestCategory
from work_time.models import TimeEntry

pytestmark = pytest.mark.django_db(transaction=True)


def check_width(page, view, name):
    for width in (360, 430) if view.phone else (1280, 1366):
        page.set_viewport_size({**view.viewport, "width": width})
        assert page.evaluate(
            """() => [document.documentElement, ...document.querySelectorAll(
            '#ticket-pane, #time-worked, #composer, #vr-form-content'
            )].every(el => el.scrollWidth <= el.clientWidth + 1)"""
        )
        if directory := os.getenv("WORK_TIME_SHOTS"):
            target = page.locator("#time-worked") if name == "history" else page
            target.screenshot(path=Path(directory) / f"{name}-{view.theme}-{width}.png")


def test_work_time(page, view):
    password = secrets.token_urlsafe(20)
    admin = make_user("time_admin", password, "admin")
    group = RequestCategory.objects.create(key="delivery", name="Delivery")
    category = RequestCategory.objects.create(key="route", name="Courier route", parent=group)
    ticket = services.create_request(
        actor=admin,
        category=category,
        subject="Confirm collection time",
        first_entry_kind="note",
        first_entry_body="The office asked for an earlier collection.",
        channel="phone",
    )
    sign_in(page, admin.username, password)
    page.goto(reverse("work_time:settings"))
    dialog = page.locator("#vr-form-dialog")
    dialog.get_by_label("Selected categories", exact=True).check()
    pick(field(dialog, "Categories"), str(category.pk))
    field(dialog, "Reason").fill("Measure the time spent on dispatch.")
    check_width(page, view, "settings")
    dialog.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Time worked settings saved.", exact=True)).to_be_visible()

    page.goto(reverse("desk:request-list") + "?view=all")
    number = page.get_by_role("link", name=ticket.number, exact=True)
    if not view.phone:
        toggle(page)
    number.press("Enter")
    panel = page.locator("#time-worked")
    expect(panel).to_contain_text("Time required")
    add = panel.get_by_role("link", name="Record time")
    add.press("Enter")
    expect(field(dialog, "Duration")).to_be_focused()
    page.keyboard.press("Escape")
    expect(add).to_be_focused()
    add.press("Enter")
    field(dialog, "Duration").fill("20")
    field(dialog, "Work note").fill("Checked dispatch log.")
    check_width(page, view, "record")
    dialog.get_by_role("button", name="Record time").press("Enter")
    expect(panel).to_contain_text("20 min")
    expect(panel).not_to_contain_text("Time required")
    panel.get_by_text("Time entries (1)").press("Enter")
    panel.get_by_role("link", name="Correct time").press("Enter")
    expect(field(dialog, "Duration")).to_have_value("20")
    field(dialog, "Duration").fill("15")
    save = dialog.get_by_role("button", name="Correct time")
    save.press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    expect(field(dialog, "Duration")).to_have_value("15")
    check_width(page, view, "correction")
    field(dialog, "Reason").fill("Excluded the break.")
    save.press("Enter")
    expect(panel).to_contain_text("15 min")
    if not view.phone:
        expect(page.locator("#ticket-pane")).to_be_visible()
        page.get_by_role("link", name="Full page").click()
    composer = page.locator("#composer")
    field(composer, "Message").fill("Courier confirmed the new time.")
    composer.get_by_text("Time worked (optional, staff only)").press("Enter")
    field(composer, "Work note").fill("Phone call.")
    field(composer, "Duration").fill("5")
    check_width(page, view, "composer")
    composer.get_by_role("button", name="Send").click()
    expect(panel).to_contain_text("Time entries (2)")
    panel.get_by_text("Time entries (2)").press("Enter")
    panel.get_by_text("Earlier versions (1)").press("Enter")
    expect(panel.get_by_text("Reason: Excluded the break.")).to_be_visible()
    expect(panel.locator(".vr-count")).to_have_text("20 min")
    expect(panel.get_by_text("Phone call.")).to_be_visible()
    panel.scroll_into_view_if_needed()
    check_width(page, view, "history")
    assert TimeEntry.objects.count() == 3
    assert not page.console_errors
