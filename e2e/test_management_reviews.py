"""Record a meeting and complete an assigned action through the staff workspace."""

import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field
from playwright.sync_api import Locator, Page, expect

from accounts.models import User
from core.lookups import staff_label
from management_reviews import services
from management_reviews.models import Review

pytestmark = pytest.mark.django_db(transaction=True)

DESKTOP = {"width": 1280, "height": 860}
PHONE = {"width": 360, "height": 800}
VIEWS = (PHONE, {"width": 430, "height": 900}, DESKTOP)
SEED_REVIEW = "Example client service review"
SEED_ACTION = "Check the client directory handover"


def check_layout(surface: Locator, output: str | None, name: str, theme: str) -> None:
    page = surface.page
    original = page.viewport_size
    for scheme in ("light", "dark") if output else (theme,):
        page.emulate_media(color_scheme=scheme)
        expect(page.locator("html")).to_have_attribute("data-bs-theme", scheme)
        for viewport in VIEWS:
            page.set_viewport_size(viewport)
            expect(surface).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                f"{name} overflows at {viewport['width']}px in {scheme} mode"
            )
            if output:
                filename = f"management-reviews-{name}-{viewport['width']}-{scheme}.png"
                page.screenshot(path=Path(output) / filename, full_page=True)
    page.set_viewport_size(original)
    page.emulate_media(color_scheme=theme)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)


def press_and_wait(control: Locator, path: str, method: str = "GET"):
    with control.page.expect_response(
        lambda response: response.request.method == method and urlsplit(response.url).path == path
    ) as pending:
        control.press("Enter")
    return pending.value


def open_form(trigger: Locator, name: str) -> Locator:
    path = urlsplit(trigger.get_attribute("href")).path
    assert press_and_wait(trigger, path).ok
    dialog = trigger.page.get_by_role("dialog", name=name, exact=True)
    expect(dialog).to_be_visible()
    return dialog


def submit(dialog: Locator, name: str, path: str):
    return press_and_wait(dialog.get_by_role("button", name=name, exact=True), path, "POST")


def management_reviews_link(page: Page) -> Locator:
    return (
        page.locator("#vr-nav")
        .get_by_role("list", name="Quality")
        .get_by_role("link", name="Management reviews", exact=True)
    )


def test_supervisor_records_a_meeting_and_assigns_an_action(page: Page, sign_in_as, request):
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    sign_in_as("supervisor")
    evidence = request.config.getoption("--screenshots-dir")
    main = page.get_by_role("main")
    register = reverse("management_reviews:list")
    assert press_and_wait(management_reviews_link(page), register).ok
    expect(page).to_have_url(register)
    expect(main.get_by_role("heading", level=1, name="Management reviews")).to_be_visible()
    expect(main.get_by_text(SEED_REVIEW, exact=True)).to_be_visible()
    check_layout(main, evidence, "register", "light")

    create_path = reverse("management_reviews:create")
    trigger = main.get_by_role("link", name="New management review", exact=True)
    dialog = open_form(trigger, "New management review")
    expect(field(dialog, "Title")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    dialog = open_form(trigger, "New management review")
    check_layout(dialog, evidence, "new-review", "light")

    held_on = timezone.localdate()
    end = held_on.replace(day=1) - timedelta(days=1)
    title = "Example service handover review"
    field(dialog, "Title").fill(title)
    field(dialog, "Held on").fill(held_on.isoformat())
    field(dialog, "Period start").fill(end.replace(day=1).isoformat())
    field(dialog, "Period end").fill(end.isoformat())
    field(dialog, "Participants").fill("Example service and operations leads")
    field(dialog, "Minutes").fill("Reviewed questions about the client directory.")
    field(dialog, "Decisions").fill("Check that the contact list includes a backup.")
    assert submit(dialog, "Create review", create_path).ok

    review = Review.objects.get(title=title)
    detail_path = reverse("management_reviews:detail", args=[review.pk])
    expect(page).to_have_url(detail_path)
    expect(main.get_by_role("heading", level=1, name=review.number)).to_be_visible()
    expect(main.get_by_role("region", name="Meeting")).to_contain_text(review.decisions)
    counts = main.get_by_role("region", name="Live counts")
    expect(counts.get_by_text("Tickets opened", exact=True)).to_be_visible()
    report = reverse("desk:reports", query={"month": end.strftime("%Y-%m")})
    expect(counts.get_by_role("link", name=re.compile(r"Service by client"))).to_have_attribute(
        "href", report
    )

    edit_path = reverse("management_reviews:edit", args=[review.pk])
    dialog = open_form(main.get_by_role("link", name="Correct review"), "Correct review")
    corrected_decision = "Check that the contact list includes two backups."
    field(dialog, "Decisions").fill(corrected_decision)
    submit(dialog, "Save changes", edit_path)
    reason = field(dialog, "Reason")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(field(dialog, "Decisions")).to_have_value(corrected_decision)
    correction = "The group agreed to name two backups."
    reason.fill(correction)
    assert submit(dialog, "Save changes", edit_path).ok
    expect(dialog).to_be_hidden()
    expect(main.get_by_role("region", name="Meeting")).to_contain_text(corrected_decision)
    expect(main.get_by_role("region", name="History")).to_contain_text(correction)

    add_path = reverse("management_reviews:action-add", args=[review.pk])
    dialog = open_form(main.get_by_role("link", name="Add action", exact=True), "Add action")
    description = "Confirm the contacts listed as directory backups."
    field(dialog, "Description").fill(description)
    field(dialog, "Due date").fill((held_on + timedelta(days=10)).isoformat())
    owner = User.objects.get(username="demo_technical")
    dialog.get_by_role("combobox", name=re.compile(r"^Owner")).click()
    lookup_path = reverse("lookup", args=["management-action-owners"])
    with page.expect_response(
        lambda response: (
            urlsplit(response.url).path == lookup_path
            and parse_qs(urlsplit(response.url).query).get("q") == [owner.username]
        )
    ) as lookup:
        dialog.get_by_role("textbox", name="Filter options").fill(owner.username)
    assert lookup.value.ok
    dialog.get_by_role("option", name=staff_label(owner), exact=True).click()
    assert submit(dialog, "Add action", add_path).ok

    action = review.actions.get(description=description)
    assert action.owner_id == owner.pk
    expect(page).to_have_url(reverse("management_reviews:action-detail", args=[action.pk]))
    expect(main.get_by_role("heading", level=1, name=action.number)).to_be_visible()
    assert press_and_wait(main.get_by_role("link", name=review.number, exact=True), detail_path).ok
    actions = main.get_by_role("region", name="Follow-up actions")
    expect(actions.get_by_role("link", name=action.number, exact=True)).to_be_visible()
    check_layout(main, evidence, "review-detail", "light")
    assert not page.console_errors


def test_assignee_completes_only_their_action_on_a_phone(page: Page, sign_in_as, request):
    page.set_viewport_size(PHONE)
    page.emulate_media(color_scheme="dark")
    review = Review.objects.get(title=SEED_REVIEW)
    action = review.actions.get(description=SEED_ACTION)
    manager = User.objects.get(username="demo_supervisor")
    other = services.add_action(
        actor=manager,
        review=review,
        expected_revision=review.revision,
        description="Update the example supervisor handover note.",
        owner=manager,
        due_on=action.due_on,
    )
    sign_in_as("technical")
    evidence = request.config.getoption("--screenshots-dir")
    main = page.get_by_role("main")
    page.get_by_role("navigation", name="Quick actions").get_by_role(
        "button", name="Menu", exact=True
    ).press("Enter")
    expect(page.locator("#vr-nav")).to_be_focused()
    register = reverse("management_reviews:list")
    assert press_and_wait(management_reviews_link(page), register).ok
    expect(main.get_by_role("heading", level=1, name="Management reviews")).to_be_visible()
    expect(main.get_by_role("link", name=action.number, exact=True)).to_be_visible()
    expect(main.get_by_role("link", name=other.number, exact=True)).to_have_count(0)
    expect(main.get_by_role("link", name="New management review", exact=True)).to_have_count(0)
    assert review.title not in page.content()
    check_layout(main, evidence, "my-actions", "dark")

    due_path = reverse("due:work")
    assert page.goto(due_path).ok
    due_item = main.get_by_role("row").filter(has_text="Management review action")
    due_link = due_item.get_by_role("link", name=action.number, exact=True)
    detail_path = reverse("management_reviews:action-detail", args=[action.pk])
    assert press_and_wait(due_link, detail_path).ok
    expect(main.get_by_role("heading", level=1, name=action.number)).to_be_visible()
    expect(main.get_by_text(action.description, exact=True)).to_be_visible()
    expect(main.get_by_text(review.number, exact=True)).to_be_visible()
    expect(main.get_by_role("link", name=review.number, exact=True)).to_have_count(0)
    expect(main.get_by_role("link", name="Record history", exact=True)).to_have_count(0)
    html = page.content()
    for private_text in (review.title, review.minutes, review.decisions, other.description):
        assert private_text not in html
    check_layout(main, evidence, "assigned-action", "dark")

    complete_path = reverse("management_reviews:action-complete", args=[action.pk])
    dialog = open_form(
        page.get_by_role("link", name="Complete action", exact=True), "Complete action"
    )
    outcome = "Confirmed the example directory handover with the service desk."
    field(dialog, "Outcome").fill(outcome)
    check_layout(dialog, evidence, "complete-action", "dark")
    assert submit(dialog, "Complete action", complete_path).ok
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(detail_path)
    record = main.get_by_role("region", name="Follow-up action")
    expect(record.get_by_text("Completed", exact=True)).to_be_visible()
    expect(record.get_by_text(outcome, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Complete action", exact=True)).to_have_count(0)

    assert page.goto(due_path).ok
    expect(main.get_by_role("heading", level=1, name="Due")).to_be_visible()
    expect(due_link).to_have_count(0)
    assert not page.console_errors
    assert page.goto(reverse("management_reviews:action-detail", args=[other.pk])).status == 404
    assert page.goto(reverse("management_reviews:detail", args=[review.pk])).status == 403
