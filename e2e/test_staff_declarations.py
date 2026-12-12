"""Staff declarations through administrator, signer and named supervisor sessions."""

from pathlib import Path

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, pick, sign_out
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature

from accounts.models import User
from core.lookups import staff_label
from documents.services import laboratory_today
from training.declarations.models import DeclarationAssignment

pytestmark = pytest.mark.django_db(transaction=True)

TITLE = "Dispatch handoff declaration"
STATEMENT = "I will keep dispatch records private and disclose interests that may affect my work."
DISCLOSURE = "I volunteer with Example Dispatch Club."
EARLY_REASON = "My volunteer role ended."
STOP_REASON = "The handoff policy is being replaced."
REVIEW_NOTE = "Reviewed the former volunteer role with the dispatcher."


def _route(name, *args):
    return reverse(f"training:declarations:{name}", args=args)


def _register(page, *, phone):
    nav = page.locator("#vr-nav")
    if phone:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu", exact=True
        ).press("Enter")
        expect(nav).to_be_focused()
    nav.get_by_role("link", name="Staff declarations", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Staff declarations")


def _open_dialog(page, action):
    action_link = page.get_by_role("main").get_by_role("link", name=action, exact=True).first
    action_link.press("Enter")
    dialog = page.get_by_role("dialog", name=action, exact=True)
    expect(dialog).to_be_visible()
    return action_link, dialog


def _submit(dialog, action):
    dialog.get_by_role("button", name=action, exact=True).press("Enter")


def _check_layout(page, theme):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
    overflowing = page.locator(
        "html, main .vr-table-wrap:visible, .modal.show .modal-body"
    ).evaluate_all(
        """elements => elements.filter(el => el.scrollWidth > el.clientWidth + 1)
            .map(el => [el.className, el.scrollWidth, el.clientWidth])"""
    )
    assert not overflowing, (
        f"Horizontal overflow at {page.viewport_size['width']}px in {theme}: {overflowing}"
    )


def _evidence(page, view, pytestconfig, name, *, dialog=False, scroll_to=None):
    _check_layout(page, view.theme)
    directory = pytestconfig.getoption("--screenshots-dir")
    if not directory or view.phone or view.theme != "light":
        return

    output = Path(directory)
    output.mkdir(parents=True, exist_ok=True)
    original = page.viewport_size
    body = page.locator("#vr-form-content") if dialog else None
    scroll = body.evaluate("el => el.scrollTop") if body else None
    try:
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            for width in (360, 430, 1280):
                page.set_viewport_size({"width": width, "height": 900})
                _check_layout(page, theme)
                if scroll_to is not None:
                    scroll_to.evaluate('el => el.scrollIntoView({block: "center"})')
                elif body is not None:
                    body.evaluate("el => el.scrollTop = 0")
                assert page.locator('input[type="password"]:visible').evaluate_all(
                    "inputs => inputs.every(input => !input.value)"
                ), "Clear signing credentials before capturing a screenshot"
                page.screenshot(path=output / f"{name}-{width}-{theme}.png", full_page=not dialog)
    finally:
        page.set_viewport_size(original)
        page.emulate_media(color_scheme=view.theme)
        if body:
            body.evaluate("(el, scroll) => el.scrollTop = scroll", scroll)


def test_assign_sign_update_stop_and_review(page: Page, sign_in_as, demo, view: View, pytestconfig):
    width = (360 if view.theme == "light" else 430) if view.phone else 1280
    page.set_viewport_size({"width": width, "height": 900})
    staff = User.objects.get(username="demo_technical")
    colleague = User.objects.get(username="demo_client_services")
    account_menu = r"^Account$" if view.phone else r"^Demo "
    main = page.get_by_role("main")
    heading = main.get_by_role("heading", level=1)

    sign_in_as("admin")
    _register(page, phone=view.phone)
    _evidence(page, view, pytestconfig, "manager-register")
    _, assign = _open_dialog(page, "Assign declaration")
    pick(field(assign, "Staff members"), label=[staff_label(staff), staff_label(colleague)])
    field(assign, "Title").fill(TITLE)
    field(assign, "Statement").fill(STATEMENT)
    day = laboratory_today()
    field(assign, "First due date").fill(day.isoformat())
    interval = field(assign, "Repeat interval")
    interval.fill("6")
    _evidence(page, view, pytestconfig, "assign", dialog=True)
    interval.fill("0")
    _submit(assign, "Assign declaration")
    expect(interval).to_have_attribute("aria-invalid", "true")
    expect(interval).to_be_focused()
    expect(field(assign, "Title")).to_have_value(TITLE)
    expect(field(assign, "Statement")).to_have_value(STATEMENT)
    interval.fill("6")
    _submit(assign, "Assign declaration")
    expect(assign).to_be_hidden()
    expect(main.get_by_role("row").filter(has_text=TITLE)).to_have_count(2)
    assignment = DeclarationAssignment.objects.get(title=TITLE, person=staff)
    other_assignment = DeclarationAssignment.objects.get(title=TITLE, person=colleague)
    sign_out(page, who=account_menu)

    sign_in_as("technical")
    _register(page, phone=view.phone)
    expect(main.get_by_role("row").filter(has_text=TITLE)).to_have_count(1)
    expect(main.get_by_role("link", name="Assign declaration", exact=True)).to_have_count(0)
    assert page.request.get(_route("detail", other_assignment.pk)).status in (403, 404)
    _evidence(page, view, pytestconfig, "staff-register")
    main.get_by_role("link", name=assignment.number, exact=True).press("Enter")
    expect(heading).to_have_text(TITLE)
    expect(main.get_by_text(STATEMENT, exact=True)).to_be_visible()
    _evidence(page, view, pytestconfig, "staff-detail")
    opener, sign = _open_dialog(page, "Sign declaration")
    expect(
        sign.get_by_role("group", name="What you sign").get_by_text(STATEMENT, exact=True)
    ).to_be_visible()
    _evidence(page, view, pytestconfig, "sign", dialog=True)
    page.keyboard.press("Escape")
    expect(sign).to_be_hidden()
    expect(opener).to_be_focused()
    _, sign = _open_dialog(page, "Sign declaration")
    yes = sign.get_by_role("radio", name="Yes", exact=True)
    expect(sign.get_by_role("heading", name="Sign declaration", exact=True)).to_be_focused()
    for _ in range(10):
        if yes.evaluate("el => document.activeElement === el"):
            break
        page.keyboard.press("Tab")
    expect(yes).to_be_focused()
    yes.press("Space")
    expect(yes).to_be_checked()
    details = field(sign, "Interest details")
    page.keyboard.press("Tab")
    expect(details).to_be_focused()
    details.fill(DISCLOSURE)
    username = field(sign, "Your username")
    username.fill(staff.username)
    username.press("Tab")
    password = field(sign, "Your password")
    expect(password).to_be_focused()
    _submit(sign, "Sign declaration")
    expect(password).to_have_attribute("aria-invalid", "true")
    expect(password).to_be_focused()
    expect(password).to_have_value("")
    expect(username).to_have_value("")
    expect(details).to_have_value(DISCLOSURE)
    expect(yes).to_be_checked()
    _evidence(page, view, pytestconfig, "sign-validation", dialog=True, scroll_to=password)
    fill_signature(sign, staff.username, demo.password)
    _submit(sign, "Sign declaration")
    expect(sign).to_be_hidden()
    expect(main.get_by_text(DISCLOSURE, exact=True)).to_be_visible()
    expect(main.get_by_role("link", name="Review interest", exact=True)).to_have_count(0)
    disclosed = assignment.responses.get()

    # A later response clears the current disclosure and keeps the earlier review outstanding.
    _, sign = _open_dialog(page, "Sign declaration")
    no = sign.get_by_role("radio", name="No", exact=True)
    no.check()
    reason = field(sign, "Reason for signing early")
    reason.fill(EARLY_REASON)
    _evidence(page, view, pytestconfig, "sign-early", dialog=True, scroll_to=reason)
    fill_signature(sign, staff.username, demo.password)
    _submit(sign, "Sign declaration")
    expect(sign).to_be_hidden()
    expect(main.get_by_text(DISCLOSURE, exact=True)).to_be_visible()
    assert assignment.responses.count() == 2
    assert assignment.responses.filter(has_interest=False, reason=EARLY_REASON).exists()
    sign_out(page, who=account_menu)

    sign_in_as("supervisor")
    _register(page, phone=view.phone)
    row = main.get_by_role("row").filter(has_text=TITLE)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Awaiting review")
    main.get_by_role("link", name=assignment.number, exact=True).press("Enter")
    expect(heading).to_have_text(TITLE)
    expect(main.get_by_role("link", name="Sign declaration", exact=True)).to_have_count(0)
    _evidence(page, view, pytestconfig, "manager-detail")
    _, stop = _open_dialog(page, "Stop assignment")
    field(stop, "Reason for stopping").fill(STOP_REASON)
    _evidence(page, view, pytestconfig, "stop", dialog=True)
    _submit(stop, "Stop assignment")
    expect(stop).to_be_hidden()
    expect(main.get_by_text("Stopped", exact=True).first).to_be_visible()
    _, review = _open_dialog(page, "Review interest")
    expect(review.get_by_text(DISCLOSURE, exact=True)).to_be_visible()
    field(review, "Review note").fill(REVIEW_NOTE)
    _evidence(page, view, pytestconfig, "review", dialog=True)
    _submit(review, "Review interest")
    expect(review).to_be_hidden()
    expect(main.get_by_text(REVIEW_NOTE, exact=True)).to_be_visible()
    expect(main.get_by_role("link", name="Review interest", exact=True)).to_have_count(0)
    assignment.refresh_from_db()
    assert assignment.stop_reason == STOP_REASON
    assert disclosed.review.note == REVIEW_NOTE
    _evidence(page, view, pytestconfig, "stopped-reviewed")
    assert not page.console_errors, "\n".join(page.console_errors)
