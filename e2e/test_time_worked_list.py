"""Show the optional time column and filter tickets in the shared grid controls."""

import re
import secrets

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import make_user, pick, sign_in
from playwright.sync_api import expect

from desk.models import EntryKind
from desk.services import create_request
from taxonomy.models import RequestCategory
from work_time.services import record

pytestmark = pytest.mark.django_db(transaction=True)
COLUMN = "Time worked (min)"


def test_show_sort_and_filter_time_worked(page, view):
    password = secrets.token_urlsafe(18)
    agent = make_user("time_reader", password, "client_services")
    group = RequestCategory.objects.create(name="Help", key="help")
    category = RequestCategory.objects.create(name="Delivery", key="delivery", parent=group)

    def ticket(subject):
        return create_request(
            actor=agent,
            category=category,
            subject=subject,
            first_entry_body="Follow up with the delivery team.",
            first_entry_kind=EntryKind.NOTE,
            channel="phone",
        )

    no_time, worked = ticket("New delivery query"), ticket("Delivery update")
    record(
        actor=agent,
        ticket=worked,
        expected_revision=worked.revision,
        worked_on=timezone.localdate(),
        minutes=95,
    )
    sign_in(page, agent.username, password)
    page.goto(reverse("desk:request-list", query={"view": "all"}))

    toolbar = page.get_by_role("search", name="Filter tickets")
    filter_sort = page.get_by_role("button", name=re.compile("^Filter and sort"))
    cells = page.locator(f'#ticket-list td[data-vr-label="{COLUMN}"]')
    expect(cells).to_have_count(0)
    if view.phone:
        filter_sort.click()
    toolbar.get_by_role("button", name="Columns", exact=True).click()
    columns = page.get_by_role("dialog", name="Columns")
    choice = columns.get_by_role("checkbox", name=COLUMN, exact=True)
    expect(choice).not_to_be_checked()
    with page.expect_response(lambda response: response.url.endswith("/preferences/")) as saved:
        choice.check()
    assert saved.value.status == 204
    page.keyboard.press("Escape")
    expect(columns).to_be_hidden()
    expect(cells).to_have_count(2)
    for width in (360, 430) if view.phone else (1366,):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    if view.phone:
        expect(filter_sort).to_be_focused()
        filter_sort.click()
        sort_links = page.get_by_role("dialog", name="Filter and sort")
    else:
        sort_links = page.locator("#ticket-list thead")
    sort_links.get_by_role("link", name=re.compile("^Time worked")).click()
    expect(page).to_have_url(re.compile(r"sort=-time_worked"))
    expect(cells).to_have_text(["95", "0"])

    if view.phone:
        filter_sort.click()
    toolbar.get_by_role("button", name="More filters").click()
    pick(toolbar.get_by_role("combobox", name="Time worked", exact=True), label="No time")
    toolbar.get_by_role("button", name="Apply", exact=True).click()
    expect(page.locator("#ticket-list .vr-row-link")).to_have_text([no_time.number])
    expect(cells).to_have_text(["0"])

    page.get_by_role("button", name="Help", exact=True).click()
    help_drawer = page.get_by_role("dialog", name="Page documentation")
    help_drawer.get_by_role("searchbox", name="Find a field or action").fill("Time worked")
    expect(help_drawer.get_by_text(COLUMN, exact=True)).to_be_visible()
    assert not page.console_errors
