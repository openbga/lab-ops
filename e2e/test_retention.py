"""Review synthetic ticket retention and change holds in Chromium at phone and desktop widths.

Pass --screenshots-dir .local/retention-shots to capture the journey in both themes.
"""

import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import demo_password
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect

from core.models import Lab
from desk.models import EntryKind, ServiceRequest, Status
from desk.services import change_status, create_request
from locations.models import INITIAL_LABORATORY_ID, STARTER, PerformingLaboratory
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db(transaction=True)

STATEMENT = "Review electronic records under the example laboratory's records procedure."
PERIOD_REASON = "Adopt the ticket period in the example procedure."
PLACE_REASON = "Keep this ticket for the example records review."
RELEASE_REASON = "The example records review is complete."


@pytest.fixture
def retention_lab():
    Lab.objects.update_or_create(
        pk=1,
        defaults={"name": "Example Reference Laboratory", "record_retention_statement": STATEMENT},
    )
    PerformingLaboratory.objects.get_or_create(pk=INITIAL_LABORATORY_ID, defaults=STARTER)
    password = demo_password()
    admin = make_user("retention-admin", password, "admin")
    group = RequestCategory.objects.create(key="example-services", name="Example services")
    category = RequestCategory.objects.create(
        key="example-information", name="Example information", parent=group
    )

    def ticket(subject):
        return create_request(
            actor=admin,
            category=category,
            subject=subject,
            first_entry_kind=EntryKind.NOTE,
            first_entry_body="An example question about opening hours.",
            channel="phone",
        )

    active = ticket("Example question still open")
    closed = ticket("Example question answered")
    closed = change_status(
        actor=admin,
        request=closed,
        expected_revision=closed.revision,
        status=Status.RESOLVED,
        summary="Shared the example reception hours.",
    )
    closed = change_status(
        actor=admin, request=closed, expected_revision=closed.revision, status=Status.CLOSED
    )
    past = timezone.now() - timedelta(days=90)
    ServiceRequest.objects.filter(pk=closed.pk).update(
        created_at=past, resolved_at=past, closed_at=past
    )
    return admin, password, active, closed


def check_layout(page, target, directory, stage, width, theme):
    expect(target).to_be_visible()
    geometry = page.evaluate("""() => ({
        width: document.documentElement.clientWidth,
        scrollWidth: document.documentElement.scrollWidth,
    })""")
    assert geometry["scrollWidth"] <= geometry["width"] + 1, (stage, geometry)
    assert target.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), stage
    if directory:
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=output / f"{stage}-{width}-{theme}.png", animations="disabled")


def open_action(scope, name):
    scope.get_by_role("link", name=name, exact=True).press("Enter")
    dialog = scope.page.get_by_role("dialog", name=name, exact=True)
    expect(dialog.get_by_role("button", name="Close form", exact=True)).to_be_enabled()
    return dialog


def check_help(page, opener, title):
    opener.press("Enter")
    panel = page.get_by_role("dialog", name="Page documentation")
    heading = panel.get_by_role("heading", name=title, level=2, exact=True)
    expect(heading).to_be_focused()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(opener).to_be_focused()


def filter_records(page, width, show, *, source="tickets", query=""):
    toolbar = page.get_by_role("search", name="Filter retention review")
    if width < 576:
        page.get_by_role("button", name=re.compile(r"^Filter and sort")).press("Enter")
        expect(page.get_by_role("dialog", name="Filter and sort", exact=True)).to_be_focused()
    field(toolbar, "Search").fill(query)
    pick(field(toolbar, "Record type"), value=source)
    pick(field(toolbar, "Show"), value=show)
    toolbar.get_by_role("button", name="Apply", exact=True).press("Enter")
    filters = {"category": ["tickets"], "source": [source], "mode": [show]}
    if query:
        filters["q"] = [query]
    page.wait_for_url(lambda url: parse_qs(urlsplit(url).query) == filters)
    expect(page.get_by_role("heading", name="Retention review", level=1)).to_be_visible()


def expect_return_to_filters(page, before):
    previous = urlsplit(before)
    page.wait_for_url(
        lambda url: (
            urlsplit(url).path == previous.path
            and parse_qs(urlsplit(url).query) == parse_qs(previous.query)
        )
    )


@pytest.mark.parametrize("width", [360, 430, 1280])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_admin_reviews_retention_and_changes_a_hold(
    page, retention_lab, pytestconfig, width, theme
):
    admin, password, active, closed = retention_lab
    page.set_viewport_size({"width": width, "height": 880})
    page.emulate_media(color_scheme=theme)
    sign_in(page, admin.username, password)
    page.goto(reverse("record-retention"))

    def check(target, stage):
        check_layout(page, target, pytestconfig.getoption("--screenshots-dir"), stage, width, theme)

    main = page.get_by_role("main")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
    expect(main.get_by_text(STATEMENT, exact=True)).to_be_visible()
    check(main, "record-retention")
    main.get_by_role("link", name="Tickets", exact=True).press("Enter")
    expect(main.get_by_role("heading", name="Retention review", level=1)).to_be_visible()
    expect(main.get_by_text("No review period set", exact=True)).to_be_visible()
    expect(main.get_by_role("link", name=closed.number, exact=True)).to_have_count(0)
    check_help(page, page.get_by_role("button", name="Help", exact=True), "Retention review")

    opener = main.get_by_role("link", name="Set review period", exact=True)
    period = open_action(main, "Set review period")
    expect(field(period, "Amount")).to_be_focused()
    check_help(page, period.get_by_role("button", name="Help", exact=True), "Set review period")
    page.keyboard.press("Escape")
    expect(period).to_be_hidden()
    expect(opener).to_be_focused()

    period = open_action(main, "Set review period")
    field(period, "Amount").fill("14")
    pick(field(period, "Unit"), value="days")
    check(period, "set-review-period")
    submit = period.get_by_role("button", name="Set review period", exact=True)
    submit.press("Enter")
    expect(field(period, "Reason")).to_have_attribute("aria-invalid", "true")
    expect(field(period, "Reason")).to_be_focused()
    expect(field(period, "Amount")).to_have_value("14")
    field(period, "Reason").fill(PERIOD_REASON)
    submit.press("Enter")
    expect(period).to_be_hidden()
    due_ticket = page.get_by_role("link", name=closed.number, exact=True)
    active_ticket = page.get_by_role("link", name=active.number, exact=True)
    expect(due_ticket).to_be_visible()
    expect(main.get_by_role("row").filter(has=due_ticket)).to_contain_text("Past period")
    expect(active_ticket).to_have_count(0)
    check(main, "retention-review")

    period = open_action(main, "Set review period")
    expect(period.get_by_text(PERIOD_REASON, exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(period).to_be_hidden()

    filter_records(page, width, "all", query=active.number)
    expect(due_ticket).to_have_count(0)
    expect(active_ticket).to_be_visible()
    filtered_url = page.url
    row = main.get_by_role("row").filter(has=active_ticket)
    expect(row).to_contain_text("Not started")
    hold = open_action(row, "Place hold")
    expect(field(hold, "Reason")).to_be_focused()
    field(hold, "Reason").fill(PLACE_REASON)
    check(hold, "place-hold")
    hold.get_by_role("button", name="Place hold", exact=True).press("Enter")
    expect(hold).to_be_hidden()
    expect_return_to_filters(page, filtered_url)
    expect(row).to_contain_text("On hold")

    filter_records(page, width, "held", query=active.number)
    expect(active_ticket).to_be_visible()
    filtered_url = page.url
    release = open_action(row, "Release hold")
    expect(field(release, "Reason")).to_be_focused()
    expect(release.get_by_text(PLACE_REASON, exact=True)).to_be_visible()
    field(release, "Reason").fill(RELEASE_REASON)
    check(release, "release-hold")
    release.get_by_role("button", name="Release hold", exact=True).press("Enter")
    expect(release).to_be_hidden()
    expect_return_to_filters(page, filtered_url)
    expect(active_ticket).to_have_count(0)
    expect(main.get_by_text("No records on hold match these filters", exact=True)).to_be_visible()
    check(main, "no-held-records")

    filter_records(page, width, "all", query=active.number)
    hold = open_action(row, "Place hold")
    expect(hold.get_by_text(PLACE_REASON, exact=True)).to_be_visible()
    expect(hold.get_by_text(RELEASE_REASON, exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(hold).to_be_hidden()
    expect(active_ticket).to_have_attribute(
        "href", reverse("desk:request-detail", args=[active.pk])
    )
    active_ticket.press("Enter")
    expect(main.get_by_role("heading", level=1)).to_contain_text(active.subject)
    assert not page.console_errors


def test_staff_can_read_the_statement_without_review_actions(page):
    Lab.objects.update_or_create(
        pk=1,
        defaults={"name": "Example Reference Laboratory", "record_retention_statement": STATEMENT},
    )
    password = demo_password()
    staff = make_user("retention-staff", password, "client_services")
    sign_in(page, staff.username, password)
    page.goto(reverse("record-retention"))
    main = page.get_by_role("main")
    expect(main.get_by_role("heading", name="Record retention", level=1)).to_be_visible()
    expect(main.get_by_text(STATEMENT, exact=True)).to_be_visible()
    expect(main.get_by_role("link", name="Set review period", exact=True)).to_have_count(0)
    expect(main.get_by_role("link", name="Tickets", exact=True)).to_have_count(0)
    assert page.goto(reverse("retention:review")).status == 403


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_setting_a_review_period_has_a_full_page_fallback(page, retention_lab):
    admin, password, _, _ = retention_lab
    sign_in(page, admin.username, password)
    overview = reverse("record-retention")
    page.goto(overview)
    main = page.get_by_role("main")
    tickets = main.get_by_role("row").filter(
        has=page.get_by_role("link", name="Tickets", exact=True)
    )
    tickets.get_by_role("link", name="Set review period", exact=True).press("Enter")
    expect(main.get_by_role("heading", name="Set review period", level=1)).to_be_visible()
    field(main, "Amount").fill("14")
    field(main, "Unit").select_option("days")
    field(main, "Reason").fill(PERIOD_REASON)
    main.get_by_role("button", name="Set review period", exact=True).press("Enter")
    expect(page).to_have_url(overview)
    expect(tickets.get_by_text("14 days", exact=True)).to_be_visible()
