"""A portal reader finds and acknowledges a synthetic notice in both themes and layouts."""

import pytest
from conftest import View
from django.urls import reverse
from helpers import contrast_failures, make_user, sign_in, theme_samples
from playwright.sync_api import Page, expect
from test_documentation import help_article, open_help

from accounts.models import User
from client_notices.models import Acknowledgement
from client_notices.tests.factories import post_notice
from clients.models import Client

pytestmark = pytest.mark.django_db(transaction=True)


def check_layout(page: Page, view: View):
    sizes = (
        ({"width": 360, "height": 780}, view.viewport, {"width": 430, "height": 900})
        if view.phone
        else (view.viewport,)
    )
    for size in sizes:
        page.set_viewport_size(size)
        assert page.evaluate("document.documentElement.scrollWidth") <= size["width"]
        if view.phone:
            nav = page.get_by_role("navigation", name="Portal", exact=True)
            links = nav.get_by_role("link").all()
            expect(nav.get_by_role("link", name="Instructions", exact=True)).to_be_visible()
            bounds = [link.bounding_box() for link in links]
            assert len({box["y"] for box in bounds}) == 1
            for box in bounds:
                assert box["height"] >= 44 and box["width"] >= 44
                assert box["x"] >= 0 and box["x"] + box["width"] <= size["width"]
    page.set_viewport_size(view.viewport)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    assert not contrast_failures(theme_samples(page))


def check_help(page: Page, document_id: str, text: str):
    open_help(page)
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", document_id)
    expect(help_article(page)).to_contain_text(text)
    page.get_by_role("button", name="Close documentation").click()
    expect(page.locator(".vr-topbar [data-vr-documentation-toggle]")).to_be_focused()


def test_the_portal_reader_acknowledges_a_notice_and_sees_the_new_count(
    page: Page, demo, view: View, settings
):
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    manager = User.objects.get(username="demo_admin")
    organization = Client.objects.create(name="Example Society", account_number="EXSOCIETY")
    reader = make_user("notice_reader", demo.password, client=organization)
    title = "Reception desk opening hours"
    body = "The reception desk opens at nine. Example reference " + "SYNTHETIC" * 22
    notice = post_notice(manager, client=organization, title=title, body=body)
    other = post_notice(
        manager,
        client=Client.objects.get(account_number="EXWATER"),
        title="Water office closure",
    )

    sign_in(page, reader.username, demo.password)
    expect(page).to_have_url(reverse("portal:home"))
    notices = page.get_by_role("region", name="Notices", exact=True)
    expect(notices.get_by_text("1 notice to acknowledge")).to_be_visible()
    expect(notices.get_by_role("link", name=title)).to_be_visible()
    check_layout(page, view)
    check_help(page, "portal-home", "All notices")

    notices.get_by_role("link", name="All notices").click()
    expect(page.get_by_role("heading", level=1, name="Notices")).to_be_visible()
    expect(page.get_by_role("link", name="Water office closure")).to_have_count(0)
    active_nav = page.get_by_role("navigation", name="Portal").get_by_role("link", name="Notices")
    expect(active_nav).to_have_attribute("aria-current", "page")
    first_row = page.get_by_role("row", name=title, exact=False)
    expect(first_row.get_by_text("Acknowledgement requested")).to_be_visible()
    check_layout(page, view)
    assert first_row.bounding_box()["y"] < view.viewport["height"] - 144
    check_help(page, "portal-notices", "Find a notice to acknowledge")

    page.get_by_role("link", name=title).click()
    expect(page.get_by_role("heading", level=1, name=title)).to_be_visible()
    expect(page.get_by_role("region", name="Notice text").get_by_text(body)).to_be_visible()
    expect(active_nav).to_have_attribute("aria-current", "page")
    check_layout(page, view)
    check_help(page, "portal-notice", "Acknowledge a notice")

    acknowledge = page.get_by_role("button", name="Acknowledge notice")
    if view.phone:
        assert acknowledge.bounding_box()["height"] >= 44
    acknowledge.focus()
    expect(acknowledge).to_be_focused()
    acknowledge.press("Enter")
    expect(page.get_by_text("Notice acknowledged.")).to_be_visible()
    expect(page.get_by_text("Acknowledged", exact=True)).to_be_visible()
    expect(acknowledge).to_have_count(0)
    assert Acknowledgement.objects.filter(recipient__notice=notice, recipient__user=reader).exists()

    active_nav.click()
    expect(page.get_by_text("0 notices to acknowledge")).to_be_visible()
    expect(first_row.get_by_text("Acknowledged", exact=True)).to_be_visible()
    assert page.console_errors == []
    assert page.goto(reverse("portal:notice", args=[other.pk])).status == 404
