"""Post and withdraw a site notice in the staff dialog in desktop and phone themes."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import contrast_failures, field, make_user, pick, sign_in, theme_samples
from playwright.sync_api import Page, expect

from client_notices import services
from client_notices.models import Notice
from client_notices.selectors import today
from client_notices.tests.factories import post_notice
from clients.models import Client, ClientSite, PortalAccess

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def notice_workspace(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    password = "x-Example-fonts-147!"
    manager = make_user("notice_lead", password, "supervisor")
    organization = Client.objects.create(name="Pinecrest Collection Services", account_number="PCS")
    site = ClientSite.objects.create(client=organization, name="East Desk", code="EAST")
    member = make_user("avery.patel", password, client=organization)
    access = PortalAccess.objects.create(user=member, client=organization)
    access.sites.add(site)
    colleague = make_user("jo.brooks", password, client=organization)
    PortalAccess.objects.create(user=colleague, client=organization, whole_organization=True)
    make_user("lee.west", password, client=organization)

    post_notice(
        manager,
        client=organization,
        title="Service desk summer hours",
        body="See the updated service desk hours next month.",
        starts_on=today() + timedelta(days=7),
        requires_acknowledgement=False,
    )
    post_notice(
        manager,
        client=organization,
        title="Supply pickup location",
        body="Collect supply orders at the east entrance during the lobby refresh.",
    )
    return manager, password, member, colleague


def _capture(page, pytestconfig, view, stage):
    if directory := pytestconfig.getoption("--screenshots-dir"):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        viewport = "phone" if view.phone else "desktop"
        page.screenshot(path=path / f"staff-notices-{stage}-{viewport}-{view.theme}.png")


def _inside_document(page):
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
    )


def test_staff_review_acknowledgement_tracking_and_withdrawal(
    page: Page, view, notice_workspace, pytestconfig
):
    width = (360 if view.theme == "light" else 430) if view.phone else 1280
    page.set_viewport_size({**view.viewport, "width": width})
    manager, password, member, colleague = notice_workspace
    sign_in(page, manager.username, password)
    page.goto(reverse("client_notices:list"))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_role("heading", name="Client notices", exact=True).first).to_be_visible()
    expect(page.get_by_text("Service desk summer hours", exact=True)).to_be_visible()
    _inside_document(page)
    _capture(page, pytestconfig, view, "list")

    create = page.get_by_role("link", name="New client notice", exact=True)
    create.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    heading = dialog.locator("#vr-form-title")
    expect(heading).to_have_text("New client notice")
    expect(field(dialog, "Title")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(create).to_be_focused()

    create.press("Enter")
    title = "Adjusted collection desk hours"
    body = "The collection desk opens at 10:00 on Monday. Usual hours resume Tuesday."
    field(dialog, "Title").fill(title)
    field(dialog, "Notice text").fill(body)
    field(dialog, "Request acknowledgement").check()
    pick(field(dialog, "Sites"), label="East Desk (EAST) · Pinecrest Collection Services (PCS)")
    dialog.get_by_role("button", name="Review notice", exact=True).press("Enter")
    expect(heading).to_have_text("Review notice")
    expect(heading).to_be_focused()
    expect(dialog.get_by_text(body, exact=True)).to_be_in_viewport()
    expect(dialog.get_by_text(member.username, exact=True)).to_be_visible()
    expect(dialog.get_by_text(colleague.username, exact=True)).to_be_visible()
    expect(dialog.get_by_text("lee.west", exact=True)).to_have_count(0)
    assert not Notice.objects.filter(title=title).exists()
    _inside_document(page)
    _capture(page, pytestconfig, view, "review")

    dialog.get_by_role("button", name="Edit notice", exact=True).press("Enter")
    expect(heading).to_have_text("New client notice")
    expect(field(dialog, "Title")).to_be_focused()
    expect(field(dialog, "Title")).to_have_value(title)
    expect(field(dialog, "Notice text")).to_have_value(body)
    expect(field(dialog, "Request acknowledgement")).to_be_checked()
    review = dialog.get_by_role("button", name="Review notice", exact=True)
    expect(review).to_be_enabled()
    review.press("Enter")
    expect(heading).to_have_text("Review notice")
    post = dialog.get_by_role("button", name="Post notice", exact=True)
    expect(post).to_be_enabled()
    post.press("Enter")

    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Client notice posted.", exact=True)).to_be_visible()
    notice = Notice.objects.get(title=title)
    expect(page.get_by_role("heading", level=1, name=notice.number, exact=True)).to_be_visible()
    assert notice.recipient_count == 2
    services.acknowledge(member, notice)
    page.reload()
    expect(page.get_by_text("1 acknowledged", exact=True)).to_be_visible()
    acknowledged = page.get_by_role("row", name=re.compile(re.escape(member.username)))
    expect(acknowledged.get_by_text("Acknowledged", exact=True)).to_be_visible()
    outstanding = page.get_by_role("row", name=re.compile(re.escape(colleague.username)))
    expect(outstanding.get_by_text("Not acknowledged", exact=True)).to_be_visible()
    expect(outstanding.get_by_role("link", name=re.compile("New follow-up ticket"))).to_be_visible()
    _inside_document(page)
    assert contrast_failures(theme_samples(page)) == []
    _capture(page, pytestconfig, view, "record")

    if view.phone:
        page.get_by_role("button", name="Filter and sort").click()
    filters = page.get_by_role("search", name="Filter recipients")
    pick(field(filters, "Acknowledgement"), label="Not acknowledged")
    filters.get_by_role("button", name="Apply", exact=True).click()
    expect(outstanding).to_be_visible()
    expect(acknowledged).to_have_count(0)

    page.get_by_role("link", name="Withdraw notice", exact=True).press("Enter")
    expect(heading).to_have_text("Withdraw notice")
    reason = field(dialog, "Reason")
    withdraw = dialog.get_by_role("button", name="Withdraw notice", exact=True)
    expect(withdraw).to_be_enabled()
    withdraw.press("Enter")
    expect(reason).to_be_focused()
    expect(dialog.get_by_text("This field is required.", exact=True)).to_be_visible()
    reason.fill("The collection desk schedule changed.")
    withdraw.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Client notice withdrawn.", exact=True)).to_be_visible()
    expect(page.get_by_text("The collection desk schedule changed.", exact=True)).to_be_visible()
    expect(page.get_by_text("1 acknowledged", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Withdraw notice", exact=True)).to_have_count(0)
    _inside_document(page)
    assert page.console_errors == []
