"""The Due list, phone filter sheet, record navigation, and reminder settings dialog."""

import os
import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_article, open_help
from test_phone_layout import PROBE

from approvals.tests.test_runtime import step, waiting
from core.models import Lab, LabCertificate
from desk.tests.test_contract import new_request
from due.models import ReminderPolicy
from request_forms.models import RequestTemplate
from request_forms.tests.test_values import staff_raise
from taxonomy.models import RequestCategory
from teams.models import TeamMembership
from ticket_tasks.tests.test_services import add

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def due_work():
    password = "Synthetic-only-1821"
    admin = make_user("due-admin", password, "admin")
    group = RequestCategory.objects.create(key="staff-work", name="Staff work")
    category = RequestCategory.objects.create(key="follow-up", name="Follow-up", parent=group)
    Lab.objects.create(name="Example Laboratory")
    today = timezone.localdate()
    task_days = (-4, -1, 0, 10)
    tasks = []
    for day in task_days:
        ticket = new_request(admin, category, subject="Confirm delivery")
        TeamMembership.objects.get_or_create(user=admin, team=ticket.team)
        tasks.append(
            add(ticket, admin, ticket.team, assignee=admin, due_date=today + timedelta(days=day))
        )
    LabCertificate.objects.create(
        authority="Example registry", number="LAB-1042", valid_until=today + timedelta(days=15)
    )
    template = RequestTemplate.objects.create(key="delivery", name="Delivery", category=category)
    step(template, 1, admin, target_hours=2)
    submitter = make_user("due-submitter", password, "client_services")
    approval = waiting(staff_raise(submitter, template, {}))
    return admin, password, tasks, approval


def _capture(page, view, surface):
    if evidence := os.getenv("DUE_EVIDENCE_DIR"):
        width = page.viewport_size["width"]
        page.screenshot(path=Path(evidence) / f"{surface}-{width}-{view.theme}.png")


def _fits(page, view):
    geometry = page.evaluate(PROBE)
    assert geometry["overflow"] == 0
    if view.phone:
        assert not geometry["small"]


def test_due_filters_keep_the_view_and_reminders_save_in_the_dialog(page, view, due_work):
    actor, password, tasks, approval = due_work
    page.set_viewport_size({**view.viewport, "width": 360 if view.phone else 1366})
    sign_in(page, actor.username, password)
    url = reverse("due:work")
    page.goto(url)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_role("heading", level=1, name="Due")).to_be_visible()
    table = page.get_by_role("table", name="Due work")
    rows = table.locator("tbody tr")
    expect(rows).to_have_count(6)
    expect(rows.first).to_contain_text("Overdue")
    expect(rows.last).to_contain_text("Valid until")
    approval_time = rows.filter(has_text="Approval decision").locator("time")
    expect(approval_time).to_have_attribute("datetime", re.compile(r"T\d{2}:\d{2}:\d{2}"))
    seconds = int(approval.due_at.replace(microsecond=0).timestamp())
    assert approval_time.evaluate("el => Date.parse(el.dateTime)") == (
        seconds * 1000 + approval.due_at.microsecond // 1000
    )
    if view.phone:
        expect(rows.first.locator("td").first).to_have_attribute("data-vr-label", "Work type")
        assert rows.first.bounding_box()["y"] < view.viewport["height"] - 64
        page.set_viewport_size({**view.viewport, "width": 430})
        _fits(page, view)
        page.set_viewport_size({**view.viewport, "width": 360})
    _fits(page, view)
    _capture(page, view, "due")

    open_help(page)
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", "due-work")
    page.get_by_role("button", name="Close documentation").click()

    page.get_by_role("button", name="Views", exact=True).press("Enter")
    page.get_by_role("link", name=tasks[0].team.name, exact=True).last.click()
    expect(page).to_have_url(re.compile(r"\?team=\d+$"))
    expect(rows).to_have_count(5)

    if view.phone:
        page.get_by_role("button", name=re.compile("^Filter and sort")).press("Enter")
        filters = page.get_by_role("dialog", name="Filter and sort")
        expect(filters).to_be_focused()
    else:
        filters = page.get_by_role("search", name="Filter due work")
    pick(field(filters, "Timing"), label="Overdue only")
    filters.get_by_role("button", name="Apply", exact=True).click()
    expect(page).to_have_url(re.compile(r"\bteam=\d+"))
    expect(page).to_have_url(re.compile(r"\boverdue=1"))
    expect(rows).to_have_count(2)
    rows.first.get_by_role("link", name=tasks[0].ticket.number).click()
    detail = reverse("desk:request-detail", args=[tasks[0].ticket_id])
    expect(page).to_have_url(re.compile(rf"{detail}#task-{tasks[0].pk}$"))

    page.goto(url)
    trigger = page.get_by_role("main").get_by_role("link", name="Reminders", exact=True)
    trigger.press("Enter")
    dialog = page.get_by_role("dialog", name="Reminders")
    expect(dialog).to_contain_text("Reminders are off")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    _fits(page, view)
    _capture(page, view, "reminders")
    dialog.get_by_role("button", name="Help", exact=True).click()
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", "due-reminders")
    page.get_by_role("button", name="Close documentation").click()
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()

    trigger.press("Enter")
    expect(dialog).to_be_visible()
    field(dialog, "Remind before due").fill("3")
    field(dialog, "Reason").fill("Trial reminder schedule")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(dialog).to_contain_text("Enter a whole number of days from 1 to 365.")
    expect(field(dialog, "Remind before due")).to_have_value("3")
    field(dialog, "Repeat when overdue").fill("2")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Reminder settings saved.")).to_be_visible()
    assert ReminderPolicy.objects.get().ahead_days == 3
    assert not page.console_errors
