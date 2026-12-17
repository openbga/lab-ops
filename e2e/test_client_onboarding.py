"""Work a client onboarding checklist and inspect its history in Chromium.

Pass --screenshots-dir .local/onboarding-shots to save the surfaces in both themes at
360, 430 and 1280 pixels.
"""

import re
import secrets
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import contrast_failures, field, make_user, pick, theme_samples
from playwright.sync_api import expect
from test_checklists import open_dialog, submit, switch_account
from test_documentation import help_article

from clients.services import create_client
from core.lookups import staff_label
from core.models import Lab
from core.modules import set_enabled
from locations.models import INITIAL_LABORATORY_ID, STARTER, PerformingLaboratory

pytestmark = pytest.mark.django_db(transaction=True)

TITLE = "Set up dispatch"
STEPS = (
    "Confirm the courier schedule",
    "Review portal accounts",
    "Confirm the agreement review",
)
ASSIGNMENT_REASON = "The new dispatch coordinator handles this step."
CORRECTION_COMMENT = "The coordinator confirmed the Tuesday courier schedule."
CORRECTION_REASON = "The courier schedule arrived after the initial review."
CANCELLATION_REASON = "The client kept the original pickup arrangement."

SCREENSHOT_VIEWS = [(width, theme) for width in (1280, 360, 430) for theme in ("light", "dark")]


@pytest.fixture
def onboarding(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    password = secrets.token_urlsafe(20)
    admin = make_user("demo_admin", password, "admin")
    manager = make_user("demo_account_manager", password, "account_manager")
    original = make_user("demo_technical", password, "technical")
    replacement = make_user("demo_dispatch", password, "technical")
    Lab.objects.create(name="Example Dispatch Laboratory")
    PerformingLaboratory.objects.get_or_create(pk=INITIAL_LABORATORY_ID, defaults=STARTER)
    set_enabled(
        actor=admin,
        key="checklists",
        enabled=True,
        expected_revision=0,
        reason="Set up the example dispatch desk.",
    )
    client = create_client(
        actor=manager, name="Example Water Utility", account_number="EXWATER", country="US"
    )
    return password, manager, original, replacement, client


@pytest.fixture
def capture(page, width, theme, request):
    """Check every surface in the current view and optionally capture all supported views."""
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=theme)
    output = request.config.getoption("--screenshots-dir") if width == 1280 else None
    issues = []

    def capture_surface(surface, dialog=None, *, reveal=None):
        for shot_width, shot_theme in SCREENSHOT_VIEWS if output else [(width, theme)]:
            if output:
                page.set_viewport_size({"width": shot_width, "height": 900})
                page.emulate_media(color_scheme=shot_theme)
            expect(page.locator("html")).to_have_attribute("data-bs-theme", shot_theme)
            case = f"onboarding-{surface}-{shot_width}-{shot_theme}"
            if page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
                issues.append(f"{case} has horizontal page overflow")
            if dialog is not None and dialog.locator(".modal-body").evaluate(
                "el => el.scrollWidth > el.clientWidth + 1"
            ):
                issues.append(f"{case} has horizontal dialog overflow")
            issues.extend(f"{case} {issue}" for issue in contrast_failures(theme_samples(page)))
            if output:
                if reveal is not None:
                    reveal.scroll_into_view_if_needed()
                page.screenshot(path=Path(output) / f"{case}.png")
        if output:
            page.set_viewport_size({"width": width, "height": 900})
            page.emulate_media(color_scheme=theme)

    yield capture_surface
    assert not issues, "\n".join(issues)


def main_link(page, label):
    return page.get_by_role("main").get_by_role("link", name=label, exact=True)


def step_row(page, label):
    return (
        page.get_by_role("table", name="Steps", exact=True)
        .get_by_role("row")
        .filter(has_text=label)
    )


def step_action(row, label):
    menu = row.get_by_role("button", name=re.compile(r"^Actions\b"))
    if menu.count():
        menu.press("Enter")
    return row.get_by_role("link", name=re.compile(rf"^{label}\b"))


def panel(page):
    return page.get_by_role("region", name="Onboarding", exact=True)


def start_checklist(page, user, day, capture, *, title=TITLE):
    from checklists.onboarding.models import OnboardingRun

    setup = title == TITLE
    opener = panel(page).get_by_role("link", name="Start checklist", exact=True)
    dialog = open_dialog(page, opener, "Start checklist")
    if setup:
        expect(field(dialog, "Title")).to_be_focused()
        page.keyboard.press("Escape")
        expect(opener).to_be_focused()
        dialog = open_dialog(page, opener, "Start checklist")
        capture("start", dialog)
    field(dialog, "Title").fill(title)
    if not setup:
        pick(field(dialog, "Purpose"), label="Account change")
    labels = field(dialog, "Steps")
    labels.fill("\n".join(STEPS) if setup else STEPS[0])
    pick(field(dialog, "Assigned to"), label=staff_label(user))
    field(dialog, "Due date").fill(day.isoformat())
    if setup:
        capture("start-assignment", dialog, reveal=field(dialog, "Due date"))
        labels.fill(f"{STEPS[0]}\n{STEPS[0]}")
        submit(dialog, "Start checklist")
        expect(labels).to_have_attribute("aria-invalid", "true")
        expect(labels).to_be_focused()
        expect(labels).to_have_value(f"{STEPS[0]}\n{STEPS[0]}")
        expect(field(dialog, "Title")).to_have_value(title)
        assert not OnboardingRun.objects.filter(title=title).exists()
        capture("start-validation", dialog)
        labels.fill("\n".join(STEPS))
    submit(dialog, "Start checklist")
    expect(dialog).to_be_hidden()
    run = OnboardingRun.objects.get(title=title)
    expect(page.get_by_role("heading", level=1, name=run.number, exact=True)).to_be_visible()
    return run


def change_assignment(page, replacement, day, capture):
    row = step_row(page, STEPS[0])
    dialog = open_dialog(page, step_action(row, "Change assignment"), "Save assignment")
    capture("change-assignment", dialog)
    pick(field(dialog, "Assigned to"), label=staff_label(replacement))
    field(dialog, "Due date").fill(day.isoformat())
    field(dialog, "Reason for change").fill(ASSIGNMENT_REASON)
    submit(dialog, "Save assignment")
    expect(dialog).to_be_hidden()
    expect(row).to_contain_text(replacement.get_full_name())


def record_and_correct(page, capture):
    row = step_row(page, STEPS[0])
    dialog = open_dialog(page, step_action(row, "Record result"), "Save result")
    capture("record-result", dialog)
    help_button = dialog.get_by_role("button", name="Help", exact=True)
    help_button.press("Enter")
    article = help_article(page)
    expect(article).to_be_visible()
    expect(article).to_have_attribute("data-vr-documentation-id", "checklists-onboarding-record")
    capture("result-help", dialog)
    page.get_by_role("button", name="Close documentation").press("Enter")
    expect(article).to_be_hidden()
    expect(help_button).to_be_focused()

    not_applicable = dialog.get_by_role("radio", name="Not applicable", exact=True)
    not_applicable.press("Space")
    submit(dialog, "Save result")
    comment = field(dialog, "Comment")
    expect(comment).to_have_attribute("aria-invalid", "true")
    expect(comment).to_be_focused()
    expect(not_applicable).to_be_checked()
    capture("result-validation", dialog)
    comment.fill("The new schedule was unavailable at the time of review.")
    submit(dialog, "Save result")
    expect(row).to_contain_text("Not applicable")

    dialog = open_dialog(page, step_action(row, "Correct result"), "Save correction")
    done = dialog.get_by_role("radio", name="Done", exact=True)
    expect(not_applicable).to_be_checked()
    expect(not_applicable).to_be_enabled()
    not_applicable.press("ArrowUp")
    expect(done).to_be_checked()
    comment.fill(CORRECTION_COMMENT)
    capture("correct-result", dialog)
    submit(dialog, "Save correction")
    reason = field(dialog, "Reason for correction")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(comment).to_have_value(CORRECTION_COMMENT)
    expect(done).to_be_checked()
    capture("correction-validation", dialog)
    reason.fill(CORRECTION_REASON)
    submit(dialog, "Save correction")
    expect(row).to_contain_text("Done")
    expect(row).to_contain_text(CORRECTION_COMMENT)


def finish_checklist(page, capture):
    for label in STEPS[1:]:
        row = step_row(page, label)
        dialog = open_dialog(page, step_action(row, "Record result"), "Save result")
        done = dialog.get_by_role("radio", name="Done", exact=True)
        done.press("Space")
        expect(done).to_be_checked()
        submit(dialog, "Save result")
        expect(row).to_contain_text("Done")
    dialog = open_dialog(page, main_link(page, "Finish checklist"), "Finish checklist")
    capture("finish", dialog)
    submit(dialog, "Finish checklist")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("main")).to_contain_text("Finished")
    expect(page.get_by_role("link", name=re.compile("^Correct result"))).to_have_count(0)
    capture("finished")


def record_history(page, *reasons):
    main_link(page, "Record history").press("Enter")
    expect(page.get_by_role("heading", level=1, name="Record history")).to_be_visible()
    for reason in reasons:
        expect(page.get_by_role("main")).to_contain_text(reason)


@pytest.mark.parametrize(("width", "theme"), [(1280, "light"), (360, "dark")])
def test_client_onboarding_assignment_results_and_closure(page, onboarding, capture):
    from checklists.onboarding.services import start

    password, manager, original, replacement, client = onboarding
    client_url = reverse("clients:client-detail", args=[client.pk])
    register_url = reverse("checklists:onboarding-list", args=[client.pk])
    today = timezone.localdate()
    first_due = today + timedelta(days=2)
    moved_due = today - timedelta(days=1)

    switch_account(page, manager.username, password)
    page.goto(client_url)
    heading = panel(page).get_by_role("heading", name="Onboarding", exact=True)
    expect(heading).to_be_visible()
    capture("client-empty", reveal=heading)
    page.goto(register_url)
    expect(page.get_by_role("heading", name="Onboarding", level=1)).to_be_visible()
    capture("register-empty")
    page.goto(client_url)

    run = start_checklist(page, original, first_due, capture)
    run_url = reverse("checklists:onboarding-detail", args=[run.pk])
    expect(page.get_by_role("main")).to_contain_text(TITLE)
    expect(step_row(page, STEPS[0])).to_contain_text("Pending")
    expect(page.get_by_role("button", name="Finish checklist", exact=True)).to_be_disabled()
    capture("open")
    capture("open-steps", reveal=step_row(page, STEPS[0]))
    change_assignment(page, replacement, moved_due, capture)

    switch_account(page, replacement.username, password)
    due_url = f"{reverse('due:work')}?kind=onboarding-step"
    page.goto(due_url)
    due_table = page.get_by_role("table", name="Due work")
    due_step = page.get_by_role("link", name=f"{run.number}-S1", exact=True)
    due_row = due_table.get_by_role("row").filter(has=due_step)
    expect(due_row).to_contain_text("Overdue")
    expect(due_row).to_contain_text("Onboarding step")
    expect(due_row.locator("time")).to_have_attribute("datetime", moved_due.isoformat())
    expect(due_table.get_by_role("link", name=re.compile(run.number))).to_have_count(1)
    capture("due")
    due_step.press("Enter")
    expect(page.get_by_role("heading", level=1, name=run.number, exact=True)).to_be_visible()
    expect(main_link(page, "Finish checklist")).to_have_count(0)
    expect(page.get_by_role("link", name=re.compile("^Record result"))).to_have_count(1)
    record_and_correct(page, capture)
    page.goto(due_url)
    expect(page.get_by_role("link", name=re.compile(run.number))).to_have_count(0)

    switch_account(page, manager.username, password)
    page.goto(client_url)
    panel(page).get_by_role("link", name=run.number, exact=True).press("Enter")
    expect(page).to_have_url(re.compile(f"{run_url}$"))
    finish_checklist(page, capture)
    record_history(page, ASSIGNMENT_REASON, CORRECTION_REASON)
    capture("history")

    page.goto(client_url)
    cancelled = start_checklist(page, original, first_due, capture, title="Update pickups")
    dialog = open_dialog(page, main_link(page, "Cancel checklist"), "Cancel checklist")
    capture("cancel", dialog)
    field(dialog, "Reason for cancelling").fill(CANCELLATION_REASON)
    submit(dialog, "Cancel checklist")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("main")).to_contain_text("Cancelled")
    expect(page.get_by_role("link", name=re.compile("^Record result"))).to_have_count(0)
    capture("cancelled")
    record_history(page, CANCELLATION_REASON)

    for title in ("Set closing times", "Update delivery notes", "Review labels", "Confirm cover"):
        start(
            actor=manager,
            client=client,
            expected_revision=client.revision,
            title=title,
            purpose="change",
            labels=[STEPS[0]],
            assignee=original,
            due_on=first_due,
        )
    page.goto(client_url)
    expect(panel(page).get_by_role("link", name=re.compile(r"^ONB-\d+$"))).to_have_count(5)
    capture("client-populated", reveal=heading)
    panel(page).get_by_role("link", name="All checklists", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(f"{register_url}$"))
    expect(main_link(page, run.number)).to_be_visible()
    expect(main_link(page, cancelled.number)).to_be_visible()
    capture("register")
    assert not page.console_errors, "\n".join(page.console_errors)
