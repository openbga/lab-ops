"""Standing pickups for synthetic office correspondence, from the site to the portal."""

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from conftest import demo_password
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

from accounts.models import User
from clients.models import ClientSite
from clients.services import create_client, create_site, set_portal_access
from desk.models import Channel
from taxonomy.models import RequestCategory
from taxonomy.services import create_category

pytestmark = pytest.mark.django_db(transaction=True)
VIEWS = [
    pytest.param(width, theme, id=f"{width}-{theme}")
    for width in (360, 430, 1280)
    for theme in ("light", "dark")
]
ZONE = ZoneInfo("America/Chicago")
FIRST_REASON = "Use the reception desk for office correspondence."
COLLECTED_REASON = "Reception reported that the office letters were collected."
CORRECTION_REASON = "Reception confirmed the appointment was cancelled instead."
STOP_REASON = "Reception no longer needs recurring appointments."


@dataclass(frozen=True)
class Office:
    password: str
    manager: User
    reader: User
    other_site_reader: User
    site: ClientSite
    category: RequestCategory


@pytest.fixture
def office(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    password = demo_password()
    admin = make_user("correspondence_admin", password, "admin")
    manager = make_user("correspondence_manager", password, "account_manager")
    client = create_client(actor=manager, name="Example Alder Office", account_number="ALDER")
    reception = create_site(actor=manager, client_id=client.pk, name="Alder reception")
    annex = create_site(actor=manager, client_id=client.pk, name="Alder annex")
    reader = make_user("reception_reader", password, client=client)
    other_site_reader = make_user("annex_reader", password, client=client)
    for account, site in ((reader, reception), (other_site_reader, annex)):
        set_portal_access(
            actor=manager, user_id=account.pk, expected_client_id=client.pk, sites=[site]
        )
    parent = create_category(actor=admin, key="office-services", name="Office services")
    category = create_category(
        actor=admin, key="correspondence", name="Office correspondence", parent=parent
    )
    return Office(password, manager, reader, other_site_reader, reception, category)


@pytest.fixture
def display(page, request, width, theme):
    page.set_viewport_size({"width": width, "height": 860})
    page.emulate_media(color_scheme=theme)
    output = request.config.getoption("--screenshots-dir")

    def check(name, target):
        expect(target).to_be_visible()
        expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
        if output:
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            target.scroll_into_view_if_needed()
            page.screenshot(path=directory / f"pickup-{name}-{width}-{theme}.png")

    return check


def check_help(page, scope, content):
    trigger = scope.get_by_role("button", name="Help", exact=True)
    trigger.press("Enter")
    drawer = page.get_by_role("dialog", name="Page documentation")
    heading = drawer.get_by_role("heading", level=2)
    expect(heading).to_be_focused()
    expect(drawer).to_contain_text(content)
    heading.press("Escape")
    expect(drawer).to_be_hidden()
    expect(trigger).to_be_focused()


def open_form(page, action):
    name = re.compile(rf"^{re.escape(action)}\b")
    page.get_by_role("link", name=name).press("Enter")
    dialog = page.get_by_role("dialog", name=name)
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Close form", exact=True)).to_be_enabled()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    return dialog


def submit(dialog, action):
    dialog.get_by_role("button", name=action, exact=True).press("Enter")
    expect(dialog).to_be_hidden()


def fact(page, label):
    return (
        page.locator("dl.vr-facts > div")
        .filter(has=page.locator("dt").get_by_text(label, exact=True))
        .locator("dd")
    )


def create_schedule(page, office, display):
    page.goto(reverse("clients:client-detail", args=[office.site.client_id]))
    page.get_by_role("row", name=re.compile(office.site.name)).get_by_role(
        "link", name=re.compile("^Standing pickups")
    ).press("Enter")
    site_url = reverse("pickups:site", args=[office.site.client_id, office.site.pk])
    expect(page).to_have_url(site_url)
    expect(page.get_by_role("heading", level=1, name="Standing pickups")).to_be_visible()
    check_help(page, page, "Review standing pickup schedules")

    dialog = open_form(page, "New standing pickup")
    check_help(page, dialog, "Schedule recurring pickups")
    today = datetime.now(ZONE).date()
    first_date = today + timedelta(days=7 - today.weekday())
    pick(field(dialog, "Ticket category"), str(office.category.pk))
    pick(field(dialog, "Time zone"), ZONE.key)
    for weekday in ("Monday", "Wednesday"):
        dialog.get_by_role("checkbox", name=weekday, exact=True).check()
    field(dialog, "First date").fill(first_date.isoformat())
    field(dialog, "Last date").fill((first_date + timedelta(days=7)).isoformat())
    field(dialog, "Window start").fill("09:00")
    field(dialog, "Window end").fill("10:00")
    field(dialog, "Reason").fill(FIRST_REASON)
    display("create", dialog)
    submit(dialog, "Create standing pickup")
    schedule = office.site.pickup_schedules.get()
    assert schedule.first_on == first_date
    assert set(schedule.weekdays) == {0, 2}
    assert schedule.time_zone == ZONE.key
    return schedule, site_url


def record_and_correct(page, outcome, display):
    dialog = open_form(page, "Record pickup")
    check_help(page, dialog, "Record whether the pickup was collected or cancelled")
    pick(field(dialog, "Outcome"), "collected")
    field(dialog, "Reason").fill(COLLECTED_REASON)
    display("record", dialog)
    submit(dialog, "Record pickup")
    expect(outcome).to_contain_text("Collected")

    dialog = open_form(page, "Record pickup")
    dialog.get_by_text("Pickup history", exact=True).press("Enter")
    expect(dialog.get_by_text(COLLECTED_REASON, exact=True)).to_be_visible()
    pick(field(dialog, "Outcome"), "cancelled")
    field(dialog, "Reason").fill(CORRECTION_REASON)
    submit(dialog, "Record pickup")
    expect(outcome).to_contain_text("Cancelled")


@pytest.mark.parametrize(("width", "theme"), VIEWS)
def test_standing_pickup_from_site_to_portal(page: Page, office, display):
    from pickups.jobs import run_pickups

    sign_in(page, office.manager.username, office.password)
    schedule, site_url = create_schedule(page, office, display)
    starts_at = datetime.combine(schedule.first_on, time(9), ZONE)
    assert run_pickups(now=starts_at)["generated"] == 1
    occurrence = schedule.occurrences.get()
    ticket = occurrence.ticket
    assert ticket.channel == Channel.INTERNAL
    page.reload()
    stop_link = page.get_by_role("link", name=re.compile("^Stop standing pickup"))
    schedule_table = page.get_by_role("table").filter(has=stop_link)
    assert schedule_table.evaluate("el => el.scrollWidth <= el.parentElement.clientWidth")
    ticket_link = page.get_by_role("link", name=ticket.number, exact=True)
    display("site", ticket_link)
    ticket_link.press("Enter")
    expect(page).to_have_url(reverse("desk:request-detail", args=[ticket.pk]))

    window = fact(page, "Pickup window")
    outcome = fact(page, "Pickup outcome")
    window_text = f"{schedule.first_on} · 09:00–10:00 {ZONE.key}"
    expect(window).to_have_text(window_text)
    expect(outcome).to_contain_text("Pending")
    assert run_pickups(now=occurrence.ends_at)["missed"] == 1
    page.reload()
    expect(outcome).to_contain_text("Missed")
    expect(fact(page, "Pickup notices")).to_have_text("No recipients")
    display("missed", outcome)

    record_and_correct(page, outcome, display)
    assert list(occurrence.outcomes.order_by("revision").values_list("status", "reason")) == [
        ("collected", COLLECTED_REASON),
        ("cancelled", CORRECTION_REASON),
    ]
    ticket.refresh_from_db()
    assert ticket.status == "open"

    page.goto(site_url)
    dialog = open_form(page, "Stop standing pickup")
    check_help(page, dialog, "End a standing pickup schedule")
    field(dialog, "Reason").fill(STOP_REASON)
    display("stop", dialog)
    submit(dialog, "Stop standing pickup")
    expect(stop_link).to_have_count(0)
    expect(ticket_link).to_be_visible()
    assert schedule.stop.reason == STOP_REASON
    assert run_pickups(now=starts_at + timedelta(days=2))["generated"] == 0
    assert schedule.occurrences.count() == 1

    page.context.clear_cookies()
    sign_in(page, office.reader.username, office.password)
    page.goto(reverse("portal:request-list"))
    ticket_link.press("Enter")
    portal_url = reverse("portal:request-detail", args=[ticket.number])
    expect(page).to_have_url(portal_url)
    expect(window).to_have_text(window_text)
    expect(outcome).to_have_text("Missed · Cancelled")
    display("portal", outcome)
    expect(page.get_by_role("link", name="Record pickup", exact=True)).to_have_count(0)
    expect(fact(page, "Pickup notices")).to_have_count(0)
    main = page.get_by_role("main")
    for reason in (FIRST_REASON, COLLECTED_REASON, CORRECTION_REASON, STOP_REASON):
        expect(main).not_to_contain_text(reason)
    assert not page.console_errors

    page.context.clear_cookies()
    sign_in(page, office.other_site_reader.username, office.password)
    page.goto(reverse("portal:request-list"))
    expect(ticket_link).to_have_count(0)
    response = page.goto(portal_url)
    assert response.status == 404
