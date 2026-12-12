"""From a scheduled POP3 poll through an independent review to one ticket."""

import re
import secrets
from contextlib import contextmanager
from email import policy as email_policy
from email.message import EmailMessage

import pytest
from conftest import View
from django.contrib.auth.models import Permission
from django.urls import reverse
from helpers import field, make_user, pick, sign_in, sign_out
from mail_dialogs import BODY, MAILBOX, SENDER, SUBJECT
from playwright.sync_api import Page, expect
from test_ticket_mail_pages import capture, no_sideways_scroll

from clients.models import Client, ClientContact
from core.models import Lab
from desk.models import Channel, ServiceRequest
from jobs import runner
from jobs.models import JobOutcome
from taxonomy.models import RequestCategory
from ticket_mail import pop3
from ticket_mail.models import HeldMessage, MailboxItem, Receipt, Review

pytestmark = pytest.mark.django_db(transaction=True)

CATEGORY_GROUP = "Example email"
CATEGORY = "Example email pickup"
JOB = "poll_ticket_mail"


@pytest.fixture
def mailbox_lab(settings, monkeypatch):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.TICKET_MAIL_ADDRESS = MAILBOX
    settings.TICKET_MAIL_POP3_HOST = "pop.example.test"
    settings.TICKET_MAIL_POP3_PORT = 995
    settings.TICKET_MAIL_POP3_USERNAME = "example-mailbox"
    settings.TICKET_MAIL_POP3_PASSWORD = secrets.token_urlsafe(24)
    settings.TICKET_MAIL_POP3_CA_FILE = ""
    settings.SENDGRID_PARSE_PUBLIC_KEY = ""

    Lab.objects.create(name="Example Reference Laboratory")
    clinic = Client.objects.create(name="Example Clinic", account_number="EXCLIN")
    ClientContact.objects.create(
        client=clinic, name="Synthetic contact", email=SENDER, phone="+1 212 555 0100"
    )
    group = RequestCategory.objects.create(key="example-email", name=CATEGORY_GROUP)
    RequestCategory.objects.create(
        key="example-email-pickup", name=CATEGORY, parent=group, client_may_raise=True
    )

    password = secrets.token_urlsafe(22)
    make_user("mailbox_admin", password, "admin")
    supervisor = make_user("mailbox_supervisor", password, "supervisor")
    supervisor.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )

    message = EmailMessage(policy=email_policy.SMTP)
    message["From"] = SENDER
    message["To"] = MAILBOX
    message["Subject"] = SUBJECT
    message["Message-ID"] = "<pop3-browser@clinic.example.test>"
    message["Authentication-Results"] = "pop.example.test; spf=pass; dkim=pass"
    message.set_content(BODY)
    raw = message.as_bytes()
    item = pop3.Item(number=1, uid="example-mailbox-item", size=len(raw))
    commands = []

    class Inbox:
        # These are the only supported operations. A delete or other mutation fails the poll.
        def inventory(self):
            commands.append("inventory")
            return [item]

        def retrieve(self, selected):
            assert selected == item
            commands.append("retrieve")
            return raw

    @contextmanager
    def connect():
        yield Inbox()

    monkeypatch.setattr(pop3, "connect", connect)
    return password, commands


def open_from_sidebar(page, view, name, route):
    if view.phone:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu", exact=True
        ).press("Enter")
        expect(page.get_by_role("dialog", name="Primary")).to_be_focused()
    page.locator("#vr-nav").get_by_role("link", name=name, exact=True).press("Enter")
    expect(page).to_have_url(reverse(route))


def check_help(surface, article_id, text):
    trigger = surface.locator("[data-vr-documentation-toggle]:visible").first
    trigger.press("Enter")
    page = surface if isinstance(surface, Page) else surface.page
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_be_visible()
    article = help_panel.locator("[data-vr-documentation-id]")
    expect(article).to_have_attribute("data-vr-documentation-id", article_id)
    expect(article).to_contain_text(text)
    help_panel.get_by_role("button", name="Close documentation").press("Enter")
    expect(trigger).to_be_focused()


def test_schedule_review_and_release_pop3_message(page: Page, view: View, mailbox_lab):
    password, commands = mailbox_lab
    sign_in(page, "mailbox_admin", password)
    open_from_sidebar(page, view, "Ticket email", "ticket_mail:settings")
    main = page.get_by_role("main")
    settings_panel = main.get_by_role("region", name="Current settings")
    expect(settings_panel.get_by_text("Incoming mail", exact=True)).to_be_visible()
    expect(settings_panel.get_by_text("POP3 mailbox polling", exact=True)).to_be_visible()
    expect(settings_panel.get_by_text("Off", exact=True)).to_be_visible()
    no_sideways_scroll(page)
    capture(page, view, "pop3-settings-off")
    check_help(page, "ticket-mail-settings", "For POP3 mailbox polling")

    page.get_by_role("link", name="Edit ticket email", exact=True).press("Enter")
    edit = page.get_by_role("dialog", name="Edit ticket email")
    expect(edit.get_by_text("POP3 mailbox polling", exact=True)).to_be_visible()
    expect(field(edit, "Enable ticket email")).to_be_focused()
    capture(page, view, "pop3-settings-edit")
    check_help(edit, "ticket-mail-edit", "Incoming mail")
    field(edit, "Enable ticket email").check()
    pick(field(edit, "New ticket category"), label=f"{CATEGORY_GROUP} / {CATEGORY}")
    field(edit, "Reason").fill("Synthetic setup for the example mailbox.")
    edit.get_by_role("button", name="Save changes").press("Enter")
    expect(edit).to_be_hidden()
    expect(main.get_by_text("Ticket email settings saved.")).to_be_visible()
    expect(settings_panel.get_by_text("On", exact=True)).to_be_visible()
    expect(settings_panel.get_by_text(f"{CATEGORY_GROUP} / {CATEGORY}", exact=True)).to_be_visible()
    expect(settings_panel.get_by_text("Messages stay in the mailbox.", exact=False)).to_be_visible()
    capture(page, view, "pop3-settings-on")
    assert not commands

    (result,) = runner.run(only={JOB})
    assert result.outcome == JobOutcome.SUCCEEDED
    assert result.counts["processed"] == result.counts["held"] == 1
    assert commands == ["inventory", "retrieve"]
    assert not ServiceRequest.objects.exists()
    message = HeldMessage.objects.get(receipt__reason="unverified_sender")

    settings_panel.get_by_role("link", name="Scheduled jobs", exact=True).press("Enter")
    expect(page).to_have_url(reverse("jobs:overview"))
    job_row = main.get_by_role("row").filter(
        has=page.get_by_role("rowheader", name="Poll ticket mailbox", exact=True)
    )
    expect(job_row.get_by_text("Succeeded", exact=True)).to_be_visible()
    expect(job_row).to_contain_text("1 message recorded")
    expect(job_row).to_contain_text("1 message held")
    check_help(page, "jobs-overview", "Poll ticket mailbox")
    job_row.scroll_into_view_if_needed()
    capture(page, view, "pop3-scheduled-jobs")
    sign_out(page, who=r"^(E2E mailbox_admin|Account)$")

    sign_in(page, "mailbox_supervisor", password)
    open_from_sidebar(page, view, "Held email", "ticket_mail:held")
    expect(main.get_by_role("heading", level=1, name="Held email", exact=True)).to_be_visible()
    item_link = page.get_by_role("link", name=f"Email {message.pk}", exact=True)
    row = main.get_by_role("row").filter(has=item_link)
    expect(row).to_contain_text("The sender needs independent verification.")
    expect(main).not_to_contain_text(SUBJECT)
    expect(main).not_to_contain_text(SENDER)
    no_sideways_scroll(page)
    capture(page, view, "pop3-held")
    check_help(page, "ticket-mail-held", "Every eligible polled message")

    item_link.press("Enter")
    expect(main.get_by_role("heading", level=1, name="Review held email")).to_be_visible()
    expect(main.get_by_text(SENDER, exact=True)).to_be_visible()
    expect(main.get_by_text(SUBJECT, exact=True)).to_be_visible()
    expect(main.get_by_text(BODY.splitlines()[0], exact=True)).to_be_visible()
    no_sideways_scroll(page)
    capture(page, view, "pop3-review")
    check_help(page, "ticket-mail-review", "Verify the sender and message independently")

    page.get_by_role("link", name="Release held email", exact=True).press("Enter")
    release = page.get_by_role("dialog", name="Release held email", exact=True)
    verified = field(release, "I independently verified the sender and message")
    expect(verified).to_be_focused()
    capture(page, view, "pop3-release")
    check_help(release, "ticket-mail-release", "trusted contact method")
    reason = "Synthetic verification by calling the number already on record."
    field(release, "Reason").fill(reason)
    submit = release.get_by_role("button", name="Release held email", exact=True)
    submit.press("Enter")
    expect(verified).to_have_attribute("aria-invalid", "true")
    expect(verified).to_be_focused()
    expect(field(release, "Reason")).to_have_value(reason)
    assert not ServiceRequest.objects.exists()
    verified.check()
    submit.press("Enter")
    expect(release).to_be_hidden()
    expect(main.get_by_text("Held email released.")).to_be_visible()
    expect(main.get_by_text("No held email", exact=True)).to_be_visible()
    capture(page, view, "pop3-held-after-release")

    (result,) = runner.run(only={JOB})
    assert result.outcome == JobOutcome.SUCCEEDED
    assert result.counts["processed"] == 0
    assert commands == ["inventory", "retrieve", "inventory"]
    assert Receipt.objects.count() == MailboxItem.objects.count() == 1
    decision = Review.objects.get(message=message)
    ticket = ServiceRequest.objects.get()
    assert decision.ticket_id == ticket.pk and decision.reason == reason
    assert ticket.channel == Channel.EMAIL and ticket.contact.email == SENDER
    assert ticket.category.name == CATEGORY

    page.reload()
    expect(main.get_by_text("No held email", exact=True)).to_be_visible()
    open_from_sidebar(page, view, "Tickets", "desk:request-list")
    queues = page.get_by_role("navigation", name="Queues")
    if view.phone:
        page.get_by_role("button", name="Views", exact=True).press("Enter")
        queues = page.locator(".vr-view-menu")
    queues.get_by_role("link", name=re.compile(r"^All tickets\b")).press("Enter")
    expect(main.get_by_role("heading", level=1, name="All tickets")).to_be_visible()
    ticket_row = main.get_by_role("row").filter(has_text=SUBJECT)
    expect(ticket_row).to_have_count(1)
    ticket_row.get_by_role("link", name=ticket.number, exact=True).press("Enter")
    detail = reverse("desk:request-detail", args=[ticket.pk])
    expect(page).to_have_url(re.compile(rf"{re.escape(detail)}(?:\?|$)"))
    expect(main.get_by_role("heading", level=1)).to_contain_text(SUBJECT)
    assert not page.console_errors, page.console_errors
