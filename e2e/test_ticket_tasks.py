"""Administrative work from reusable form setup to an attributable ticket outcome."""

import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_article, open_help

from desk import services
from request_forms.models import RequestTemplate
from taxonomy.models import RequestCategory
from teams.models import TeamMembership, ensure_default_team
from ticket_tasks.models import Recipe, Task

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page):
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
    )


def test_ticket_tasks(page, view):
    password = secrets.token_urlsafe(20)
    actor = make_user("task_admin", password, "admin")
    team = ensure_default_team()
    TeamMembership.objects.create(team=team, user=actor)
    group = RequestCategory.objects.create(key="billing", name="Billing")
    category = RequestCategory.objects.create(key="address", name="Address change", parent=group)
    template = RequestTemplate.objects.create(
        key="address", name="Change address", category=category, offered_in_portal=False
    )
    sign_in(page, actor.username, password)
    page.goto(reverse("request_forms:template-detail", args=[template.pk]))
    dialog = page.locator("#vr-form-dialog")
    page.get_by_role("link", name="Add form task").click()
    expect(field(dialog, "Key")).to_be_focused()
    field(dialog, "Key").fill("notify")
    field(dialog, "Title").fill("Notify billing")
    field(dialog, "Wait for final approval").check()
    fits(page)
    dialog.get_by_role("button", name="Add form task").click()
    expect(page.locator("#task-recipes")).to_contain_text("Notify billing")
    assert Recipe.objects.get().after_approval

    ticket = services.create_request(
        actor=actor,
        category=category,
        subject="Office move",
        first_entry_kind="note",
        first_entry_body="Update address",
        channel="phone",
    )
    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    add = page.get_by_role("link", name="Add task", exact=True)
    add.focus()
    add.press("Enter")
    expect(field(dialog, "Title")).to_be_focused()
    field(dialog, "Title").fill("Confirm address")
    pick(field(dialog, "Assign to"), f"{team.pk}:{actor.pk}")
    field(dialog, "Due date").fill("2020-01-01")
    dialog.get_by_role("button", name="Add task").click()
    expect(page.locator("#tasks")).to_contain_text("Confirm address")
    fits(page)
    page.goto(reverse("ticket_tasks:mine"))
    expect(page.get_by_role("heading", name="My tasks", level=1)).to_be_visible()
    expect(page.locator('[data-vr-grid="ticket_tasks.tasks"] tbody')).to_contain_text("Overdue")
    for width in (360, 430) if view.phone else (1280, 1440):
        page.set_viewport_size({**view.viewport, "width": width})
        fits(page)
    open_help(page)
    expect(help_article(page)).to_contain_text("My tasks")
    page.locator("#vr-documentation").get_by_role("button", name="Close documentation").click()
    page.get_by_role("link", name=ticket.number, exact=True).click()
    page.get_by_role("link", name="Finish task").click()
    pick(field(dialog, "Outcome"), "done")
    submit = dialog.get_by_role("button", name="Finish task")
    submit.click()
    result = field(dialog, "Work done or reason for cancelling")
    expect(result).to_be_focused()
    result.fill("Confirmed with billing")
    submit.click()
    expect(page.locator("#tasks")).to_contain_text("Confirmed with billing")
    expect(page.locator("#tasks")).not_to_contain_text("Overdue")
    fits(page)
    assert Task.objects.get().finished_by == actor
    assert page.console_errors == []
