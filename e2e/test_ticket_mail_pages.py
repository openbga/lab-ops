"""The ticket email settings and review journey using synthetic messages on a test database."""

import os
import re
import secrets
from pathlib import Path

import pytest
from conftest import DESKTOP, View
from django.urls import reverse
from helpers import field, sign_in
from mail_dialogs import BODY, MAILBOX, SENDER, SUBJECT, seed_mail_pages
from playwright.sync_api import Page, expect
from test_phone_layout import PHONES, check

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def synthetic_mail_lab(settings, monkeypatch):
    from django.contrib.auth.models import Group, Permission

    from accounts.models import User
    from clients.models import Client
    from core.models import Lab

    Lab.objects.create(name="Example Reference Laboratory")
    Client.objects.create(name="Example Clinic", account_number="EXCLIN")
    password = secrets.token_urlsafe(22)
    for role, name in (("admin", "Administrator"), ("supervisor", "Supervisor")):
        actor = User.objects.create_user(
            f"demo_{role}", f"{role}@lab.example.test", password, first_name=name
        )
        actor.groups.add(Group.objects.get_or_create(name=role)[0])
        if role == "supervisor":
            actor.user_permissions.add(
                Permission.objects.get(
                    content_type__app_label="accounts", codename="view_patient_information"
                )
            )
    return seed_mail_pages(settings, monkeypatch), password


def capture(page, view, surface):
    def screenshot():
        if destination := os.environ.get("TICKET_MAIL_EVIDENCE_DIR"):
            path = Path(destination)
            path.mkdir(parents=True, exist_ok=True)
            width = page.viewport_size["width"]
            page.screenshot(path=path / f"{surface}-{width}-{view.theme}.png")

    screenshot()
    if view.phone:
        problems = []
        for size in PHONES:
            page.set_viewport_size(size)
            check(page, f"{surface} at {size['width']}px", problems)
            screenshot()
        page.set_viewport_size(view.viewport)
        assert not problems, "\n".join(problems)


def no_sideways_scroll(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def test_edit_ticket_email_in_a_dialog(page: Page, synthetic_mail_lab, view: View):
    from accounts.models import User
    from ticket_mail import policy

    item, password = synthetic_mail_lab
    sign_in(page, "demo_admin", password)
    page.goto(reverse("ticket_mail:settings"))
    expect(page.get_by_role("heading", name="Ticket email", exact=True)).to_be_visible()
    expect(page.get_by_text(MAILBOX, exact=False)).to_have_count(0)
    no_sideways_scroll(page)
    capture(page, view, "settings")

    trigger = page.get_by_role("link", name="Edit ticket email", exact=True)
    trigger.press("Enter")
    dialog = page.get_by_role("dialog", name="Edit ticket email")
    toggle = field(dialog, "Enable ticket email")
    expect(toggle).to_be_focused()
    expect(toggle).to_be_checked()
    capture(page, view, "settings-edit")
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    trigger.press("Enter")
    reason = "Synthetic: pause pending the next shift."
    field(dialog, "Reason").fill(reason)
    toggle.uncheck()

    if view.viewport == DESKTOP and view.theme == "light":
        policy.save(
            actor=User.objects.get(username="demo_admin"),
            enabled=True,
            category=item.category,
            text_categories=[item.category],
            expected_revision=policy.mailbox().revision,
            reason="Synthetic competing edit.",
        )
        dialog.get_by_role("button", name="Save changes").click()
        expect(dialog.get_by_text(re.compile("Ticket email changed"))).to_be_visible()
        expect(field(dialog, "Reason")).to_have_value(reason)
        expect(toggle).not_to_be_checked()
        expect(dialog.get_by_role("heading", name="Current settings")).to_be_visible()
        capture(page, view, "settings-stale")
    dialog.get_by_role("button", name="Save changes").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Ticket email settings saved.")).to_be_visible()
    assert not policy.mailbox().enabled


def test_review_and_decide_held_email(page: Page, synthetic_mail_lab, view: View):
    from ticket_mail import review
    from ticket_mail.models import Review

    item, password = synthetic_mail_lab
    sign_in(page, "demo_supervisor", password)
    held_url = reverse("ticket_mail:held")
    detail_url = reverse("ticket_mail:review", args=[item.pk])
    page.goto(held_url)
    row = page.get_by_role("row").filter(has_text=f"Email {item.pk}")
    expect(row).to_be_visible()
    assert SENDER not in page.content() and SUBJECT not in page.content()
    no_sideways_scroll(page)
    capture(page, view, "held")

    row.get_by_role("link").press("Enter")
    expect(page.get_by_role("heading", name="Review held email")).to_be_visible()
    expect(page.get_by_text(SENDER, exact=True)).to_be_visible()
    expect(page.get_by_text(SUBJECT, exact=True)).to_be_visible()
    expect(page.get_by_text(BODY.split("\n")[0], exact=True)).to_be_visible()
    no_sideways_scroll(page)
    capture(page, view, "review")

    page.locator("[data-vr-documentation-toggle]").first.click()
    expect(page.locator("#vr-documentation")).to_contain_text("Read the held message")
    page.get_by_role("button", name="Close documentation").press("Enter")
    dismiss = page.get_by_role("link", name="Dismiss held email", exact=True)
    dismiss.press("Enter")
    dismissal = page.get_by_role("dialog", name="Dismiss held email")
    expect(field(dismissal, "Reason")).to_be_focused()
    capture(page, view, "dismiss")
    page.keyboard.press("Escape")
    expect(dismiss).to_be_focused()
    trigger = page.get_by_role("link", name="Release held email", exact=True)
    trigger.press("Enter")
    dialog = page.get_by_role("dialog", name="Release held email")
    confirmed = field(dialog, "I independently verified the sender and message")
    expect(confirmed).to_be_focused()
    expect(dialog).not_to_contain_text(SENDER)
    capture(page, view, "release")
    dialog.get_by_role("button", name="Release held email", exact=True).press("Enter")
    expect(confirmed).to_have_attribute("aria-invalid", "true")
    expect(confirmed).to_be_focused()
    reason = "Synthetic: verified using the recorded number."
    field(dialog, "Reason").fill(reason)
    confirmed.check()
    dialog.get_by_role("button", name="Release held email", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Held email released.")).to_be_visible()
    expect(page.get_by_text("No held email", exact=True)).to_be_visible()
    decision = Review.objects.get(message=item)
    assert decision.reason == reason and decision.ticket_id
    assert not review.pending(decision.reviewer).filter(pk=item.pk).exists()
    assert page.goto(detail_url).status == 404


def test_dismiss_form_works_without_javascript(browser, live_server, synthetic_mail_lab):
    from ticket_mail.models import Review

    item, password = synthetic_mail_lab
    with browser.new_context(base_url=live_server.url, java_script_enabled=False) as context:
        page = context.new_page()
        sign_in(page, "demo_supervisor", password)
        page.goto(reverse("ticket_mail:review", args=[item.pk]))
        page.get_by_role("link", name="Dismiss held email", exact=True).click()
        expect(page.get_by_role("heading", name="Dismiss held email", level=1)).to_be_visible()
        field(page, "Reason").fill("Synthetic: a duplicate of the phone request.")
        page.get_by_role("button", name="Dismiss held email", exact=True).click()
        expect(page.get_by_text("Held email dismissed.")).to_be_visible()
    assert Review.objects.get(message=item).ticket_id is None
