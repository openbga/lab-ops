"""My work, the staff dashboard (core/dashboards.py): its rows open the lists they count, a row at
zero still shows, the page fits a phone and a desktop in both themes, and an administrator changes
the number of days after which a ticket has waited on the client too long."""

import re
from datetime import timedelta

import pytest
from conftest import View
from django.utils import timezone
from helpers import field, sign_in, sign_out
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

# The rows demo_client_services sees under Your work, in the order they are declared.
CLIENT_SERVICES_WORK = [
    "My open tickets",
    "To decide",
    "My tasks",
    "Waiting for our answer",
    "Unassigned in my teams",
    "My complaints with no decision recorded",
    "Active organizations without an active contact",
    "Due",
]


def row(page: Page, label: str):
    return page.locator(".vr-queue-link").filter(has=page.get_by_text(label, exact=True))


def count_of(link) -> int:
    return int(link.locator(".vr-queue-count").inner_text().split()[0])


def listed(page: Page) -> int:
    """How many rows the list on the page shows (every seeded list here fits one page)."""
    return page.locator("main table tbody tr").count()


def test_my_work_counts_what_its_lists_show(page: Page, demo, view: View):
    from service_levels.models import RequestClock

    # The seed leaves five business hours on this ticket. Overnight or at weekends
    # that can put its deadline outside the dashboard's wall-clock warning window.
    ticket_clock = RequestClock.objects.get(request__client_reference="ORD-TEST-000042")
    ticket_clock.resolution_due_at = timezone.now() + timedelta(minutes=30)
    ticket_clock.save(update_fields=["resolution_due_at"])

    sign_in(page, "demo_client_services", demo.password)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    work = page.get_by_role("region", name="Your work")
    risk = page.get_by_role("region", name="At risk")
    rows = work.locator(".vr-queue-link")
    expect(rows.locator("strong")).to_have_text(CLIENT_SERVICES_WORK)
    expect(risk.locator(".vr-queue-link strong")).to_have_text(["Waiting on the client too long"])
    expect(page.get_by_text("Recently added organizations")).to_have_count(0)
    # One dashboard: no tabs.
    expect(page.get_by_role("navigation", name="Dashboards")).to_have_count(0)
    # The time of the count, under the title.
    expect(page.locator(".vr-dateline")).to_contain_text(re.compile(r"Counted at \d\d:\d\d"))

    def box(locator):
        return locator.bounding_box()

    assert all(box(link)["height"] >= 44 for link in page.locator(".vr-queue-link").all())
    if view.phone:
        assert box(risk)["y"] >= box(work)["y"] + box(work)["height"]
    else:
        assert box(risk)["x"] >= box(work)["x"] + box(work)["width"]
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]

    # A part of a count says what it is in words, and a row at zero keeps the neutral tone.
    for label, clock in (("overdue", "overdue"), ("due soon", "due_soon")):
        link = work.get_by_role("link", name=re.compile(rf"^\d+ {label} · My open tickets$"))
        expected = int(link.inner_text().split()[0])
        assert expected > 0
        link.press("Enter")
        expect(page).to_have_url(re.compile(rf"/requests/\?view=my-open&clock={clock}$"))
        assert listed(page) == expected
        page.goto("/")
    expect(work.get_by_role("link", name="0 overdue · To decide")).to_have_count(0)
    nothing = row(page, "To decide")
    assert count_of(nothing) == 0
    expect(nothing).to_have_attribute("data-tone", "neutral")
    expect(page.get_by_text("Nothing is waiting for you right now.")).to_have_count(0)

    # Definitions: each row's definition, in a sheet that returns the focus where it was.
    control = work.get_by_role("button", name="Definitions")
    control.click()
    sheet = page.get_by_role("dialog", name="Definitions")
    expect(sheet).to_be_focused()
    expect(sheet).to_contain_text("Tickets assigned to you that are open or waiting.")
    expect(sheet).to_contain_text("more than 7 days")
    expect(sheet).to_contain_text("Dated work on your Due page")
    expect(sheet).not_to_contain_text("Complaints awaiting my review")  # supervisors only
    expect(sheet.get_by_role("link", name=re.compile("Dashboard settings"))).to_have_count(0)
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    expect(control).to_be_focused()

    # Each row opens the list it counts, with the filters it counts.
    waiting = row(page, "Waiting for our answer")
    expected = count_of(waiting)
    assert expected >= 1
    waiting.locator(".vr-queue-count").click()
    expect(page).to_have_url(re.compile(r"/requests/\?view=my-open&answer=waiting$"))
    expect(page.locator("main")).to_contain_text("Result not received for order ORD-TEST-000042")
    assert listed(page) == expected

    page.goto("/")
    too_long = row(page, "Waiting on the client too long")
    expect(too_long).to_contain_text("More than 7 days")
    expected = count_of(too_long)
    assert expected >= 1
    too_long.click()
    expect(page).to_have_url(
        re.compile(
            r"/requests/\?view=my-open&status=waiting_client&waiting_before=\d{4}-\d\d-\d\d$"
        )
    )
    expect(page.locator("main")).to_contain_text("Requisition missing the ordering provider")
    assert listed(page) == expected

    page.goto("/")
    undecided = row(page, "My complaints with no decision recorded")
    expected = count_of(undecided)
    assert expected >= 1
    undecided.click()
    expect(page).to_have_url(re.compile(r"/requests/\?view=all&assignee=me&complaint=undecided$"))
    expect(page.locator("main")).to_contain_text("Specimen bag left at the loading dock")
    assert listed(page) == expected
    assert page.console_errors == []


def test_each_account_sees_the_rows_of_its_own_work(page: Page, demo):
    # Technical staff do not manage client organizations: no row for them. Their overdue
    # corrective action shows as a part of the count.
    sign_in(page, "demo_technical", demo.password)
    work = page.get_by_role("region", name="Your work")
    expect(work).to_be_visible()
    expect(row(page, "Active organizations without an active contact")).to_have_count(0)
    expect(row(page, "Complaints awaiting my review")).to_have_count(0)
    due = row(page, "Due")
    expect(due).to_contain_text("Earliest date")
    expected = count_of(due)
    overdue = work.get_by_role("link", name=re.compile(r"^\d+ overdue · Due$"))
    late = int(overdue.inner_text().split()[0])
    assert 0 < late <= expected
    due.press("Enter")
    expect(page).to_have_url(re.compile(r"/due/$"))
    expect(page.get_by_role("heading", level=1, name="Due")).to_be_visible()
    assert listed(page) == expected

    page.goto("/")
    overdue.press("Enter")
    expect(page).to_have_url(re.compile(r"/due/\?overdue=1$"))
    body = page.locator("main table tbody")
    expect(body).to_contain_text("Nonconformance action")
    expect(body).to_contain_text("Software review")
    assert listed(page) == late
    expect(body.locator("tr").filter(has_text="Overdue")).to_have_count(late)

    # The account manager manages the audited area whose finding is past its response date.
    sign_out(page)
    sign_in(page, "demo_account_manager", demo.password)
    overdue.press("Enter")
    expect(page).to_have_url(re.compile(r"/due/\?overdue=1$"))
    expect(body).to_contain_text("Finding response")

    # Supervisors land on Desk oversight. Their review work moved there.
    sign_out(page)
    sign_in(page, "demo_supervisor", demo.password)
    tabs = page.get_by_role("navigation", name="Dashboards")
    expect(tabs.get_by_role("link", name="Desk oversight")).to_have_attribute(
        "aria-current", "page"
    )
    expect(row(page, "Complaints awaiting my review")).to_have_count(1)
    tabs.get_by_role("link", name="My work", exact=True).click()
    expect(row(page, "Complaints awaiting my review")).to_have_count(0)
    expect(page.get_by_role("link", name="Dashboard settings")).to_have_count(0)


def test_my_work_and_desk_oversight_open_approval_and_task_queues(page: Page, demo, view: View):
    width = (360 if view.theme == "light" else 430) if view.phone else 1280
    page.set_viewport_size({"width": width, "height": 880})
    sign_in(page, "demo_technical", demo.password)

    for label, heading, sample in (
        ("To decide", "To decide", "Review training access"),
        ("My tasks", "My tasks", "Check the training account settings"),
    ):
        expect(row(page, label)).to_be_visible()
        assert count_of(row(page, label)) == 1
        row(page, label).press("Enter")
        expect(page.get_by_role("heading", name=heading, level=1)).to_be_visible()
        expect(page.locator("main table tbody")).to_contain_text(sample)
        assert listed(page) == 1
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        page.goto("/")
        overdue = page.get_by_role("link", name=f"1 overdue · {label}", exact=True)
        overdue.press("Enter")
        expect(page).to_have_url(re.compile(r"\?overdue=1$"))
        assert listed(page) == 1
        page.goto("/")

    page.get_by_role("link", name="Desk oversight", exact=True).press("Enter")
    oversight = page.url
    for label, heading in (
        ("Overdue approvals", "To decide"),
        ("Overdue tasks", "Team tasks · Technical"),
    ):
        table = page.get_by_role("table", name="Overdue approvals and tasks by team")
        expect(table.locator("tbody tr")).to_have_count(1)
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        table.get_by_role("link", name=f"1 {label} · Technical", exact=True).press("Enter")
        expect(page.get_by_role("heading", name=heading, level=1)).to_be_visible()
        expect(page).to_have_url(re.compile(r"[?&]overdue=1$"))
        assert listed(page) == 1
        page.goto(oversight)
    assert page.console_errors == []


def test_an_administrator_sets_the_days_a_ticket_may_wait_on_the_client(
    page: Page, demo, view: View
):
    from core.models import AuditEvent, DashboardSettings

    sign_in(page, "demo_admin", demo.password)
    page.get_by_role("link", name="My work", exact=True).click()
    expect(row(page, "Waiting on the client too long")).to_contain_text("More than 7 days")
    page.get_by_role("link", name="Dashboard settings", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("heading", name="Dashboard settings")).to_be_visible()
    expect(dialog).to_contain_text("Now: waiting on the client too long after 7 days.")
    days = "Waiting on the client too long after (days)"
    expect(field(dialog, days)).to_have_value("7")
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]

    # Out of range, and no reason: refused in the dialog, which keeps what was typed.
    field(dialog, days).fill("91")
    dialog.get_by_role("button", name="Save settings", exact=True).click()
    expect(dialog).to_contain_text("Choose from 1 to 90 days.")
    expect(dialog).to_contain_text("This field is required.")
    expect(field(dialog, days)).to_have_value("91")
    assert not DashboardSettings.objects.exists()

    field(dialog, days).fill("3")
    field(dialog, "Reason").fill("Client services chase after three days.")
    dialog.get_by_role("button", name="Save settings", exact=True).click()
    expect(page.get_by_text("Dashboard settings saved.")).to_be_visible()
    expect(dialog).to_be_hidden()
    page.get_by_role("link", name="My work", exact=True).click()
    expect(row(page, "Waiting on the client too long")).to_contain_text("More than 3 days")
    assert DashboardSettings.objects.get().waiting_on_client_days == 3
    assert AuditEvent.objects.filter(action="lab.dashboard_settings_changed").count() == 1

    # The change is listed on the form, with who made it and why.
    page.get_by_role("link", name="Dashboard settings", exact=True).click()
    expect(dialog).to_be_visible()
    dialog.get_by_text("Changes to the settings (1)").click()
    expect(dialog).to_contain_text("3 days (was 7 days)")
    expect(dialog).to_contain_text("Client services chase after three days.")
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert page.console_errors == []


def test_only_an_administrator_opens_the_dashboard_settings(page: Page, demo):
    sign_in(page, "demo_supervisor", demo.password)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    response = page.goto("/dashboard/settings/")
    assert response.status == 403
    response = page.goto("/?dashboard=laboratory-setup")  # reserved for administrators
    assert response.status == 404
