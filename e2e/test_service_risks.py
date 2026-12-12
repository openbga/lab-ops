"""The Friday courier trial follows its owner from Due to the preserved retirement."""

from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import contrast_failures, field, pick, theme_samples
from playwright.sync_api import expect
from test_documentation import help_article, open_help

from accounts.models import User
from core.lookups import staff_label
from nonconformance import capa_services
from nonconformance.models import CapaOrigin, ServiceRisk

pytestmark = pytest.mark.django_db(transaction=True)


def _form(page, title):
    page.get_by_role("link", name=title, exact=True).first.press("Enter")
    dialog = page.get_by_role("dialog", name=title, exact=True)
    expect(dialog).to_be_visible()
    return dialog


def _help(page, name, dialog=None):
    if dialog:
        dialog.get_by_role("button", name="Help", exact=True).press("Enter")
    else:
        open_help(page)
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", f"risk-{name}")
    page.get_by_role("button", name="Close documentation").press("Enter")


def test_service_risk_reviews(page, sign_in_as, view, request):
    screenshots = request.config.getoption("--screenshots-dir")

    def capture(name):
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        for width in (360, 430) if view.phone else (1280,):
            page.set_viewport_size({**view.viewport, "width": width})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert page.locator(
                "#vr-form-dialog.show .modal-body, .vr-table-wrap:visible"
            ).evaluate_all("areas => areas.every(el => el.scrollWidth <= el.clientWidth + 1)"), (
                name,
                width,
            )
        page.set_viewport_size(view.viewport)
        assert not contrast_failures(theme_samples(page))
        if screenshots:
            filename = f"risk-{name}-{view.viewport['width']}-{view.theme}.png"
            page.screenshot(path=Path(screenshots) / filename, animations="disabled")

    risk = ServiceRisk.objects.get()
    assert risk.owner.username == "demo_technical"
    first = risk.first_review_on
    next_date = first + timedelta(days=14)
    supervisor = User.objects.get(username="demo_supervisor")
    capa = capa_services.raise_capa(
        actor=supervisor,
        title="Arrange backup courier cover",
        problem=risk.description,
        origin=CapaOrigin.PREVENTIVE,
    )
    sign_in_as("supervisor")
    if view.phone:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu", exact=True
        ).press("Enter")
        expect(page.get_by_role("dialog", name="Primary")).to_be_focused()
    page.get_by_role("list", name="Quality", exact=True).get_by_role(
        "link", name="Service risks", exact=True
    ).press("Enter")
    expect(page).to_have_url(reverse("nonconformance:risk-list"))
    expect(page.get_by_role("link", name=risk.number)).to_be_visible()
    capture("list")
    _help(page, "list")
    dialog = _form(page, "New service risk")
    expect(field(dialog, "Risk")).to_be_focused()
    _help(page, "create", dialog)
    field(dialog, "Risk").fill("The dispatch desk has one label printer.")
    field(dialog, "Action to take").fill("Test the spare printer.")
    pick(field(dialog, "Owner"), label=staff_label(supervisor))
    field(dialog, "Review date").fill(first.isoformat())
    capture("create")
    dialog.get_by_role("button", name="Register risk").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Service risk registered.", exact=True)).to_be_visible()

    page.context.clear_cookies()
    sign_in_as("technical")
    due = reverse("due:work", query={"kind": "risk-review"})
    page.goto(due)
    main = page.get_by_role("main")
    row = main.get_by_role("row").filter(has_text=risk.number)
    expect(row).to_contain_text(first.isoformat())
    row.get_by_role("link").press("Enter")
    expect(main.get_by_text(risk.description, exact=True)).to_be_visible()
    _help(page, "detail")
    dialog = _form(page, "Record review")
    _help(page, "review", dialog)
    trial = "The backup courier completed a Friday trial on time."
    field(dialog, "What changed").fill(trial)
    dialog.get_by_role("radio", name="Set another review date").check()
    field(dialog, "Next review date").fill(next_date.isoformat())
    pick(field(dialog, "Preventive CAPA"), label=f"{capa.number} · {capa.title}")
    capture("review")
    submit = dialog.get_by_role("button", name="Record review", exact=True)
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    reviews = main.get_by_role("table", name="Reviews", exact=True)
    expect(reviews).to_contain_text(trial)
    expect(reviews.get_by_role("link", name=capa.number)).to_be_visible()
    capture("trial")
    page.goto(due)
    expect(row).to_have_count(1)
    expect(row).to_contain_text(next_date.isoformat())
    expect(row).not_to_contain_text(first.isoformat())
    capture("due")
    row.get_by_role("link").press("Enter")

    dialog = _form(page, "Record review")
    result = "Two couriers now share Friday pickups."
    field(dialog, "What changed").fill(result)
    dialog.get_by_role("radio", name="Retire risk").check()
    submit.press("Enter")
    reason = field(dialog, "Retirement reason")
    expect(reason).to_be_focused()
    expect(field(dialog, "What changed")).to_have_value(result)
    reason.fill("Backup cover is in place.")
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(reviews).to_contain_text(trial)
    expect(reviews).to_contain_text(result)
    expect(reviews).to_contain_text("Backup cover is in place.")
    expect(main.get_by_role("button", name="Record review")).to_be_disabled()
    capture("retired")
    page.goto(due)
    expect(main.get_by_text("No matching work", exact=True)).to_be_visible()
    expect(row).to_have_count(0)
    assert page.console_errors == []
