"""Record an incident, review a year, and retrieve the earlier revision by keyboard."""

from pathlib import Path

import pytest
from django.urls import reverse
from helpers import contrast_failures, field, theme_samples
from playwright.sync_api import expect
from test_documentation import help_article, open_help

from privacy.models import Incident

pytestmark = pytest.mark.django_db(transaction=True)


def check(page, request, view, name):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    for width in (360, 430) if view.phone else (1280, 1440):
        page.set_viewport_size({**view.viewport, "width": width})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    page.set_viewport_size(view.viewport)
    assert not contrast_failures(theme_samples(page))
    if directory := request.config.getoption("--screenshots-dir"):
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        device = "phone" if view.phone else "desktop"
        page.screenshot(
            path=output / f"{name}-{view.theme}-{device}.png", full_page=name in {"list", "detail"}
        )


def test_assessment_and_discovery_year(page, request, view, sign_in_as):
    sign_in_as("supervisor")
    page.goto(reverse("privacy:incident-list"))
    example = Incident.objects.get()
    expect(page.get_by_role("link", name=example.number)).to_be_visible()
    check(page, request, view, "list")
    page.get_by_role("link", name="New incident", exact=True).press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(field(dialog, "Ticket number")).to_be_focused()
    check(page, request, view, "new")
    field(dialog, "Ticket number").fill(example.ticket.number)
    field(dialog, "What happened").fill("Training packet delivered to another desk.")
    field(dialog, "Date discovered").fill("2020-11-30")
    field(dialog, "How it was discovered").fill("Receiving desk called.")
    dialog.get_by_role("button", name="Create incident").press("Enter")
    expect(dialog).to_be_hidden()
    incident = Incident.objects.exclude(pk=example.pk).get()
    expect(page.get_by_role("heading", level=1)).to_contain_text(incident.number)
    page.get_by_role("link", name="Correct incident").press("Enter")
    expect(field(dialog, "What happened")).to_be_focused()
    check(page, request, view, "correct")
    field(dialog, "Conclusion").fill("Exercise complete.")
    field(dialog, "Reason").fill("Review finished.")
    save = dialog.get_by_role("button", name="Correct incident")
    save.press("Enter")
    expect(field(dialog, "Nature and extent of the information")).to_be_focused()
    expect(field(dialog, "Conclusion")).to_have_value("Exercise complete.")
    field(dialog, "Nature and extent of the information").fill("Only synthetic codes.")
    field(dialog, "Unauthorized user or recipient").fill("Another desk.")
    field(dialog, "Whether anyone acquired or viewed the information").fill("Returned sealed.")
    field(dialog, "How far the risk was reduced").fill("Recovered all copies.")
    save.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Exercise complete.", exact=True)).to_be_visible()
    check(page, request, view, "detail")
    open_help(page)
    expect(help_article(page)).to_contain_text("See what changed")
    page.get_by_role("button", name="Close documentation").press("Enter")
    page.get_by_role("link", name="Revision 1").press("Enter")
    expect(page.get_by_role("link", name="Current incident")).to_be_visible()
    expect(page.get_by_text("Exercise complete.", exact=True)).to_have_count(0)
    page.goto(reverse("privacy:incident-list"))
    if view.phone:
        page.get_by_role("button", name="Filter and sort").click()
    field(page, "Discovery year").fill("2020")
    page.get_by_role("button", name="Apply", exact=True).press("Enter")
    expect(page.get_by_role("link", name=incident.number)).to_be_visible()
    expect(page.get_by_role("link", name=example.number)).to_have_count(0)
    page.get_by_role("link", name=example.ticket.number, exact=True).press("Enter")
    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("link", name="Record incident", exact=True).press("Enter")
    expect(dialog).to_contain_text(example.ticket.number)
    expect(field(dialog, "Ticket number")).to_have_count(0)
    expect(field(dialog, "What happened")).to_be_focused()
    field(dialog, "What happened").press("Escape")
    expect(dialog).to_be_hidden()
    assert not page.console_errors
