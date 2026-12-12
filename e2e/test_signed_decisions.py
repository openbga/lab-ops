"""An assigned staff member signs in the ticket dialog and checks the step history."""

# ruff: noqa: F811 - shared request-form fixtures
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect

from approvals.tests.test_runtime import step, waiting
from request_forms.tests.conftest import (  # noqa: F401
    PASSWORD,
    PATIENT_SENTINEL,
    capable,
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


def test_review_sign_and_check_step_history(page, view, request, pickup, capable, portal_user):
    width = (360 if view.theme == "light" else 430) if view.phone else 1280
    page.set_viewport_size({"width": width, "height": 880})

    def check_layout(name, area):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert area.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert PATIENT_SENTINEL not in page.content()
        if output := request.config.getoption("--screenshots-dir"):
            page.screenshot(path=Path(output) / f"signed-{name}-{width}-{view.theme}.png")

    step(pickup, 1, capable, require_signature=True)
    ticket = portal_raise(
        portal_user, pickup, {"count": 3, "handling": "Frozen", "patient": PATIENT_SENTINEL}
    )
    attempt = waiting(ticket)
    sign_in(page, capable.username, PASSWORD)
    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    panel = page.locator("section[aria-labelledby=approvals-heading]")
    opener = panel.get_by_role("link", name="Sign approval decision")
    opener.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_contain_text("Review the shipping request.")
    expect(dialog).to_contain_text("Number of coolers")
    expect(dialog).to_contain_text("Frozen")
    expect(dialog).to_contain_text("Protected answers are withheld")
    expect(dialog).to_contain_text("Declining means Rejected")
    check_layout("review", dialog)
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()
    opener.press("Enter")
    # Wait for the dialog to finish opening and place focus on the first option.
    approved = dialog.get_by_role("radio", name="Approved", exact=True)
    expect(approved).to_be_focused()
    approved.press("ArrowDown")
    expect(dialog.get_by_role("radio", name="Approved with changes")).to_be_checked()
    reason = field(dialog, "Reason")
    page.keyboard.press("Tab")
    expect(reason).to_be_focused()
    reason.fill("Use the north entrance.")
    username = field(dialog, "Your username")
    password = field(dialog, "Your password")
    username.fill(capable.username)
    username.press("Tab")
    expect(password).to_be_focused()
    submit = dialog.get_by_role("button", name="Sign approval decision")
    submit.press("Enter")
    expect(password).to_be_focused()
    expect(username).to_have_value("")
    expect(reason).to_have_value("Use the north entrance.")
    expect(dialog.get_by_role("radio", name="Approved with changes")).to_be_checked()
    check_layout("validation", dialog)
    username.fill(capable.username)
    password.fill(PASSWORD)
    submit.press("Enter")
    expect(panel).to_contain_text("Approved with changes")
    panel.locator("summary").press("Enter")
    expect(panel.get_by_text("Signed by", exact=True)).to_be_visible()
    expect(panel.get_by_text("Approved", exact=True)).to_be_visible()
    checksum = panel.get_by_text(attempt.end.sign_off.checksum, exact=True)
    expect(checksum).to_be_visible()
    checksum.scroll_into_view_if_needed()
    check_layout("history", panel)
    assert page.console_errors == []
